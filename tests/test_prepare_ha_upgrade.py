"""CLI input tests for the coordinated HA upgrade publisher."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/prepare_ha_upgrade.py"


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
