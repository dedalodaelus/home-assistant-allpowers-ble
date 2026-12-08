"""Contracts for the Ruff rules enforced by the repository configuration."""

import subprocess
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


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
@pytest.mark.parametrize(
    ("rule", "source"),
    [
        (
            "C901",
            "def complex(value: int) -> int:\n"
            + "\n".join(
                f"    {'if' if index == 0 else 'elif'} value == {index}:\n"
                f"        return {index}"
                for index in range(21)
            )
            + "\n    return -1\n",
        ),
        (
            "PLR0912",
            "def branched(value: int) -> int:\n"
            + "\n".join(
                f"    if value == {index}:\n        value += 1" for index in range(16)
            )
            + "\n    return value\n",
        ),
        (
            "PLR0915",
            "def many_statements(value: int) -> int:\n"
            + "\n".join(f"    value = {index}" for index in range(81))
            + "\n    return value\n",
        ),
    ],
)
def test_structural_rules_reject_over_budget_functions(
    filename: str, rule: str, source: str
) -> None:
    result = _ruff_stdin(source, filename=filename)

    assert result.returncode != 0
    assert rule in result.stdout


@pytest.mark.parametrize(
    "source",
    [
        "def simple(value: int) -> int:\n    return value + 1\n",
        "def bounded(value: int) -> int:\n"
        + "\n".join(
            f"    if value == {index}:\n        value += 1" for index in range(15)
        )
        + "\n    return value\n",
        "def bounded_statements(value: int) -> int:\n"
        + "\n".join(f"    value = {index}" for index in range(79))
        + "\n    return value\n",
    ],
)
def test_structural_rules_accept_functions_within_budgets(source: str) -> None:
    result = _ruff_stdin(source)

    assert result.returncode == 0, result.stdout


def test_structural_rules_are_advisory_for_test_scope() -> None:
    source = (
        "def complex(value: int) -> int:\n"
        + "\n".join(
            f"    {'if' if index == 0 else 'elif'} value == {index}:\n"
            f"        return {index}"
            for index in range(21)
        )
        + "\n    return -1\n"
    )

    result = _ruff_stdin(source, filename="tests/ruff_policy_fixture.py")

    assert result.returncode == 0, result.stdout
