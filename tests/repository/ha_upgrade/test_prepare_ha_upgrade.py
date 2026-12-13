"""CLI input tests for the coordinated HA upgrade publisher."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/prepare_ha_upgrade.py"


def test_version_input_accepts_valid_and_rejects_malformed() -> None:
    valid = subprocess.run(
        [sys.executable, str(SCRIPT), "validate-version", "2026.11.4"],
        check=False,
        capture_output=True,
    )
    invalid = subprocess.run(
        [sys.executable, str(SCRIPT), "validate-version", "latest"],
        check=False,
        capture_output=True,
    )

    assert valid.returncode == 0
    assert invalid.returncode != 0


def test_optional_supersedes_input_requires_positive_ascii_number() -> None:
    valid = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "validate-version",
            "2026.11.4",
            "529",
        ],
        check=False,
        capture_output=True,
    )
    invalid_values = ["0", "-1", "５２９", "529x"]
    results = [
        subprocess.run(
            [sys.executable, str(SCRIPT), "validate-version", "2026.11.4", value],
            check=False,
            capture_output=True,
        )
        for value in invalid_values
    ]

    assert valid.returncode == 0
    assert all(result.returncode == 1 for result in results)


def test_early_version_cli_runs_without_site_packages() -> None:
    valid = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            str(SCRIPT),
            "validate-version",
            "2026.11.4",
        ],
        check=False,
        capture_output=True,
    )
    suffix = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            str(SCRIPT),
            "validate-version",
            "2026.11.4rc1",
        ],
        check=False,
        capture_output=True,
    )

    assert valid.returncode == 0
    assert suffix.returncode == 1
