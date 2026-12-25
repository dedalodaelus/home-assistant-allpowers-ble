"""Tests for the full-tree Python module-size guardrail."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml
from scripts.repository.quality import validate_repository
from scripts.repository.quality.check_module_sizes import (
    FUNCTION_SPAN_LIMITS,
    function_span_inventory,
    validate_module_sizes,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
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
    function_limits: dict[str, str] | None = None,
    exceptions: str | None = None,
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
    if exceptions is not None:
        lines.extend(["", exceptions])
    configured_function_limits = {
        scope: str(limit) for scope, limit in FUNCTION_SPAN_LIMITS.items()
    }
    configured_function_limits.update(function_limits or {})
    lines.extend(
        [
            "",
            "[tool.function-span-budgets]",
            *(
                f'"{scope}" = {limit}'
                for scope, limit in configured_function_limits.items()
            ),
        ]
    )
    (tmp_path / "pyproject.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for directory in EXPECTED_LIMITS:
        (tmp_path / directory).mkdir(parents=True)
    return tmp_path


@pytest.mark.parametrize(("scope", "limit"), FUNCTION_SPAN_LIMITS.items())
def test_function_span_boundaries_include_nested_async_methods(
    tmp_path: Path, scope: str, limit: int
) -> None:
    root = make_repository(tmp_path)
    path = root / scope / "fixture.py"
    body = "async def outer():\n" + "    pass\n" * (limit - 1)
    path.write_text(body, encoding="utf-8")
    assert validate_module_sizes(root) == []
    path.write_text(body + "    pass\n", encoding="utf-8")
    assert any(
        f"{scope}/fixture.py:1: outer spans {limit + 1}" in error
        for error in validate_module_sizes(root)
    )
    result = run_checker(root)
    assert result.returncode == 1
    assert (
        f"{scope}/fixture.py:1: outer spans {limit + 1} physical lines; "
        f"maximum is {limit}"
    ) in result.stderr


def test_function_span_counts_multiline_signature_body_but_excludes_decorator(
    tmp_path: Path,
) -> None:
    root = make_repository(tmp_path)
    source = (
        "@decorator\ndef method(\n    self,\n):\n"
        '    """Count docstrings, comments, and blank lines."""\n'
        "    # Internal comment\n\n" + "    pass\n" * 194
    )
    path = root / "custom_components/allpowers_ble" / "fixture.py"
    path.write_text(source, encoding="utf-8")
    assert validate_module_sizes(root) == []
    path.write_text(source + "    pass\n", encoding="utf-8")
    assert any(
        "custom_components/allpowers_ble/fixture.py:2: method spans 201 physical lines"
        in error
        for error in validate_module_sizes(root)
    )


def test_function_span_finds_nested_functions_and_qualified_methods(
    tmp_path: Path,
) -> None:
    root = make_repository(tmp_path)
    source = (
        "class A:\n    async def method(self):\n"
        "        def nested():\n"
        + "            pass\n" * 200
        + "        return nested()\n"
    )
    path = root / "scripts" / "fixture.py"
    path.write_text(source, encoding="utf-8")
    errors = validate_module_sizes(root)
    assert any("A.method spans 203 physical lines" in error for error in errors)
    assert any("A.method.nested spans 201 physical lines" in error for error in errors)


def test_function_span_inventory_reports_nested_source_spans(tmp_path: Path) -> None:
    root = make_repository(tmp_path)
    (root / "scripts" / "inventory.py").write_text(
        "class Worker:\n    def run(self):\n        def nested():\n            return 1\n        return nested()\n",
        encoding="utf-8",
    )
    inventory = function_span_inventory(root)
    assert ("scripts/inventory.py", "Worker.run", 4, 200) in inventory
    assert ("scripts/inventory.py", "Worker.run.nested", 2, 200) in inventory


def test_function_span_rejects_malformed_source(tmp_path: Path) -> None:
    root = make_repository(tmp_path)
    malformed = root / "tests" / "broken.py"
    malformed.write_text("def broken(:\n", encoding="utf-8")
    try:
        assert any(
            "cannot parse Python source tests/broken.py" in error
            for error in validate_module_sizes(root)
        )
    finally:
        malformed.unlink()


@pytest.mark.parametrize("raw_limit", ["201", "199", "true", '"200"', "200.0"])
def test_toml_cannot_change_function_span_limit(tmp_path: Path, raw_limit: str) -> None:
    root = make_repository(tmp_path, function_limits={"scripts": raw_limit})
    assert validate_module_sizes(root) == [
        "function-span limit for scripts must equal approved fixed limit 200"
    ]


def test_toml_cannot_add_function_span_exception(tmp_path: Path) -> None:
    root = make_repository(tmp_path)
    path = root / "pyproject.toml"
    path.write_text(
        path.read_text(encoding="utf-8") + '\n"scripts/fixture.py" = 300\n',
        encoding="utf-8",
    )
    assert validate_module_sizes(root) == [
        "[tool.function-span-budgets] must define exactly "
        "custom_components/allpowers_ble, scripts, tests"
    ]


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


@pytest.mark.parametrize("scope", ["scripts", "tests"])
def test_exact_path_exception_boundaries_and_isolation(
    tmp_path: Path, scope: str
) -> None:
    normal = EXPECTED_LIMITS[scope]
    maximum = normal + 2
    relative = f"{scope}/exception.py"
    reason = "Maintainer-approved cohesive module; see issue review."
    exception = (
        f'[tool.module-size-budgets.exceptions."{relative}"]\n'
        f"max_lines = {maximum}\nreason = {reason!r}"
    )
    root = make_repository(tmp_path, exceptions=exception)
    write_source(root, relative, normal)
    assert validate_module_sizes(root) == []
    write_source(root, relative, normal + 1)
    assert validate_module_sizes(root) == []
    write_source(root, relative, maximum)
    assert validate_module_sizes(root) == []
    write_source(root, f"{scope}/unrelated.py", normal + 1)
    assert validate_module_sizes(root) == [
        f"{scope}/unrelated.py: {normal + 1} physical lines exceeds fixed maximum "
        f"{normal}; refactor the module"
    ]
    write_source(root, relative, maximum + 1)
    assert validate_module_sizes(root) == [
        f"{relative}: {maximum + 1} physical lines exceeds approved maximum "
        f"{maximum}; refactor the module",
        f"{scope}/unrelated.py: {normal + 1} physical lines exceeds fixed maximum "
        f"{normal}; refactor the module",
    ]


def test_module_exception_does_not_disable_function_span_check(
    tmp_path: Path,
) -> None:
    relative = "scripts/exception.py"
    root = make_repository(
        tmp_path,
        exceptions=(
            f'[tool.module-size-budgets.exceptions."{relative}"]\n'
            'max_lines = 650\nreason = "approved"'
        ),
    )
    source = "def too_long():\n" + "    pass\n" * 200 + "pass\n" * 400
    (root / relative).write_text(source, encoding="utf-8")
    expected = f"{relative}:1: too_long spans 201 physical lines; maximum is 200"

    assert validate_module_sizes(root) == [expected]
    result = run_checker(root)
    assert result.returncode == 1
    assert expected in result.stderr
    assert "exceeds approved maximum" not in result.stderr


@pytest.mark.parametrize(
    ("exceptions", "relative", "diagnostic"),
    [
        ("exceptions = 1", "scripts/existing.py", "exceptions] must be a table"),
        (
            '[tool.module-size-budgets.exceptions."scripts/existing.py"]\nmax_lines = 650',
            "scripts/existing.py",
            "must define exactly max_lines and reason",
        ),
        (
            '[tool.module-size-budgets.exceptions."scripts/existing.py"]\nmax_lines = true\nreason = "approved"',
            "scripts/existing.py",
            "must be an integer",
        ),
        (
            '[tool.module-size-budgets.exceptions."scripts/existing.py"]\nmax_lines = 650.0\nreason = "approved"',
            "scripts/existing.py",
            "must be an integer",
        ),
        (
            '[tool.module-size-budgets.exceptions."scripts/existing.py"]\nmax_lines = "650"\nreason = "approved"',
            "scripts/existing.py",
            "must be an integer",
        ),
        (
            '[tool.module-size-budgets.exceptions]\n"scripts/existing.py" = 650',
            "scripts/existing.py",
            "must be a table",
        ),
        *[
            (
                f'[tool.module-size-budgets.exceptions."scripts/existing.py"]\nmax_lines = {value}\nreason = "approved"',
                "scripts/existing.py",
                "must be greater than 600 and no greater than 900",
            )
            for value in (600, 901)
        ],
        (
            '[tool.module-size-budgets.exceptions."scripts/existing.py"]\nmax_lines = 650\nreason = "  "',
            "scripts/existing.py",
            "reason for scripts/existing.py must be nonempty text",
        ),
        (
            '[tool.module-size-budgets.exceptions."scripts/*.py"]\nmax_lines = 650\nreason = "approved"',
            "scripts/existing.py",
            "invalid exact Python source path",
        ),
        (
            '[tool.module-size-budgets.exceptions."scripts/../outside.py"]\nmax_lines = 650\nreason = "approved"',
            "scripts/existing.py",
            "invalid exact Python source path",
        ),
        (
            '[tool.module-size-budgets.exceptions."docs/file.py"]\nmax_lines = 650\nreason = "approved"',
            "scripts/existing.py",
            "outside owned source scopes",
        ),
        (
            '[tool.module-size-budgets.exceptions."scripts/missing.py"]\nmax_lines = 650\nreason = "approved"',
            "scripts/existing.py",
            "existing owned Python source file",
        ),
        (
            '[tool.module-size-budgets.exceptions."scripts"]\nmax_lines = 650\nreason = "approved"',
            "scripts/existing.py",
            "invalid exact Python source path",
        ),
    ],
)
def test_invalid_exact_path_exceptions_are_rejected(
    tmp_path: Path, exceptions: str, relative: str, diagnostic: str
) -> None:
    root = make_repository(tmp_path, exceptions=exceptions)
    write_source(root, relative, 1)
    assert any(diagnostic in error for error in validate_module_sizes(root))


def test_exception_cannot_authorize_another_file_or_exceed_scope_ceiling(
    tmp_path: Path,
) -> None:
    relative = "custom_components/allpowers_ble/exception.py"
    exceptions = (
        f'[tool.module-size-budgets.exceptions."{relative}"]\n'
        'max_lines = 900\nreason = "approved"'
    )
    root = make_repository(tmp_path, exceptions=exceptions)
    write_source(root, relative, 900)
    assert validate_module_sizes(root) == []
    write_source(root, relative, 901)
    write_source(root, "custom_components/allpowers_ble/other.py", 601)
    assert validate_module_sizes(root) == [
        f"{relative}: 901 physical lines exceeds approved maximum 900; refactor the module",
        "custom_components/allpowers_ble/other.py: 601 physical lines exceeds "
        "fixed maximum 600; refactor the module",
    ]


@pytest.mark.parametrize(
    ("scope", "normal", "ceiling"),
    [
        ("custom_components/allpowers_ble", 600, 900),
        ("scripts", 600, 900),
        ("tests", 1000, 1500),
    ],
)
def test_absolute_exception_ceilings_are_independent_and_inclusive(
    tmp_path: Path, scope: str, normal: int, ceiling: int
) -> None:
    relative = f"{scope}/exception.py"
    root = make_repository(
        tmp_path,
        exceptions=(
            f'[tool.module-size-budgets.exceptions."{relative}"]\n'
            f'max_lines = {ceiling}\nreason = "approved"'
        ),
    )
    write_source(root, relative, ceiling)
    assert validate_module_sizes(root) == []

    invalid_root = tmp_path / "above-ceiling"
    invalid_root.mkdir()
    invalid = make_repository(
        invalid_root,
        exceptions=(
            f'[tool.module-size-budgets.exceptions."{relative}"]\n'
            f'max_lines = {ceiling + 1}\nreason = "approved"'
        ),
    )
    write_source(invalid, relative, 1)
    assert validate_module_sizes(invalid) == [
        f"module-size exception max_lines for {relative} must be greater than "
        f"{normal} and no greater than {ceiling}"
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
            "legacy allowances are prohibited",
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
            "name": "Python source-size budgets",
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

    config.write_text(
        config.read_text(encoding="utf-8").replace("scripts = 601", "scripts = 600"),
        encoding="utf-8",
    )
    source = checkout / "scripts" / "function_span_violation.py"
    source.write_text("def too_long():\n" + "    pass\n" * 200, encoding="utf-8")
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
        output = result.stdout + result.stderr
        assert result.returncode != 0
        assert (
            "scripts/function_span_violation.py:1: too_long spans 201 physical "
            "lines; maximum is 200"
        ) in output


def test_repository_validator_scopes_runner_cache_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(validate_repository, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)

    assert validate_repository.main(["--clean-tree"]) == 0
    assert "Repository cache validation passed" in capsys.readouterr().out

    cache = tmp_path / "scripts" / "__pycache__"
    cache.mkdir(parents=True)
    assert validate_repository.main(["--clean-tree"]) == 1
    assert "generated Python cache present" in capsys.readouterr().err


def test_repository_validator_requires_and_checks_release_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(validate_repository, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)

    assert validate_repository.main(["--release-archive"]) == 1
    assert "release archive is missing" in capsys.readouterr().err

    archive_path = tmp_path / "dist" / "allpowers_ble.zip"
    archive_path.parent.mkdir()
    notices = {
        "LICENSE": b"authoritative MIT license",
        "THIRD_PARTY_NOTICES.md": b"authoritative third-party notices",
    }
    for name, content in notices.items():
        (tmp_path / name).write_bytes(content)
    with ZipFile(archive_path, "w") as archive:
        for name in (
            "__init__.py",
            "manifest.json",
            "translations/en.json",
            "translations/es.json",
            "brand/icon.png",
        ):
            archive.writestr(name, b"valid")
        for name, content in notices.items():
            archive.writestr(name, content)

    assert validate_repository.main(["--release-archive"]) == 0
    assert "Release archive layout validation passed" in capsys.readouterr().out

    with ZipFile(archive_path, "w") as archive:
        archive.writestr("__init__.py", b"valid")
        archive.writestr("manifest.json", b"valid")
        archive.writestr("translations/en.json", b"{}")
        archive.writestr("translations/es.json", b"{}")
        archive.writestr("brand/icon.png", b"valid")
        archive.writestr("LICENSE", b"altered")
        archive.writestr("THIRD_PARTY_NOTICES.md", notices["THIRD_PARTY_NOTICES.md"])

    assert validate_repository.main(["--release-archive"]) == 1
    error = capsys.readouterr().err
    assert "release archive notice differs from repository: LICENSE" in error
