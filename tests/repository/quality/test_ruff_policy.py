"""Contracts for the Ruff rules enforced by the repository configuration."""

import json
import subprocess
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


def _ruff_stdin(
    source: str,
    *,
    filename: str = "custom_components/allpowers_ble/ruff_policy_fixture.py",
) -> subprocess.CompletedProcess[str]:
    command = ["ruff", "check"]
    command.extend(["--stdin-filename", filename, "-"])
    return subprocess.run(
        command,
        check=False,
        capture_output=True,
        cwd=REPOSITORY_ROOT,
        input=source,
        text=True,
    )


def _ruff_codes(source: str, *, filename: str) -> set[str]:
    result = subprocess.run(
        ["ruff", "check", "--output-format", "json", "--stdin-filename", filename, "-"],
        check=False,
        capture_output=True,
        cwd=REPOSITORY_ROOT,
        input=source,
        text=True,
    )
    diagnostics = json.loads(result.stdout)
    return {diagnostic["code"] for diagnostic in diagnostics}


def _conditional_source(conditions: int) -> str:
    lines = ["def conditional_measured(value: int) -> int:"]
    for index in range(conditions):
        keyword = "if" if index == 0 else "elif"
        lines.extend((f"    {keyword} value == {index}:", f"        return {index}"))
    lines.append("    return -1")
    return "\n".join(lines) + "\n"


def _branch_source(branches: int) -> str:
    lines = ["def branch_measured(value: int) -> int:"]
    for index in range(branches):
        lines.extend((f"    if value == {index}:", "        value += 1"))
    lines.append("    return value")
    return "\n".join(lines) + "\n"


def _statement_source(assignments: int) -> str:
    lines = ["def statement_measured(value: int) -> int:"]
    lines.extend(f"    value = {index}" for index in range(assignments))
    lines.append("    return value")
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize(
    ("rule", "source"),
    [
        (
            "UP035",
            "from typing import Callable\n"
            "def invoke(callback: Callable[[], None]) -> None:\n"
            "    callback()\n",
        ),
        (
            "RUF100",
            "value = 1  # noqa: F401\n",
        ),
        (
            "PGH003",
            "def ignored_type_error(value: int) -> int:\n"
            "    return value  # type: ignore\n",
        ),
        (
            "PGH004",
            "value = 1  # noqa\n",
        ),
        (
            "PT011",
            "import pytest\n"
            "def test_broad_exception() -> None:\n"
            "    with pytest.raises(ValueError):\n"
            "        raise ValueError('invalid value')\n",
        ),
        (
            "SIM115",
            "def read_file(path: str) -> str:\n"
            "    file = open(path)\n"
            "    return file.read()\n",
        ),
        (
            "ASYNC240",
            "from pathlib import Path\n"
            "async def resolve_path() -> Path:\n"
            "    return Path('.').resolve()\n",
        ),
    ],
)
def test_configured_ruff_command_rejects_selected_rule(rule: str, source: str) -> None:
    result = _ruff_stdin(source)

    assert result.returncode != 0
    assert rule in result.stdout


def test_existing_pyflakes_check_remains_active() -> None:
    result = _ruff_stdin("import os\n")

    assert result.returncode != 0
    assert "F401" in result.stdout


@pytest.mark.parametrize(
    "filename",
    [
        "custom_components/allpowers_ble/ruff_policy_fixture.py",
        "scripts/ruff_policy_fixture.py",
    ],
)
def test_complexity_budget_boundary_is_exact(filename: str) -> None:
    at_limit = _ruff_codes(_conditional_source(19), filename=filename)
    above_limit = _ruff_codes(_conditional_source(20), filename=filename)

    assert "C901" not in at_limit
    assert "C901" in above_limit


@pytest.mark.parametrize(
    "filename",
    [
        "custom_components/allpowers_ble/ruff_policy_fixture.py",
        "scripts/ruff_policy_fixture.py",
    ],
)
def test_branch_budget_boundary_is_exact(filename: str) -> None:
    at_limit = _ruff_codes(_branch_source(15), filename=filename)
    above_limit = _ruff_codes(_branch_source(16), filename=filename)

    assert "PLR0912" not in at_limit
    assert "PLR0912" in above_limit


@pytest.mark.parametrize(
    "filename",
    [
        "custom_components/allpowers_ble/ruff_policy_fixture.py",
        "scripts/ruff_policy_fixture.py",
    ],
)
def test_statement_budget_boundary_is_exact(filename: str) -> None:
    at_limit = _ruff_codes(_statement_source(80), filename=filename)
    above_limit = _ruff_codes(_statement_source(81), filename=filename)

    assert "PLR0915" not in at_limit
    assert "PLR0915" in above_limit


def test_nested_test_scope_ignores_only_structural_rules() -> None:
    source = (
        "import os\n"
        + _conditional_source(20)
        + _branch_source(16)
        + _statement_source(81)
    )

    codes = _ruff_codes(source, filename="tests/nested/ruff_policy_fixture.py")

    assert codes == {"F401"}
