"""Contracts for the Ruff rules enforced by the repository configuration."""

import subprocess
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _ruff_stdin(source: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "ruff",
            "check",
            "--stdin-filename",
            "custom_components/allpowers_ble/ruff_policy_fixture.py",
            "-",
        ],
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
