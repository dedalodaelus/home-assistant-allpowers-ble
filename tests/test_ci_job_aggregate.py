"""Behavioral tests for the CI required-job aggregate command."""

from __future__ import annotations

import subprocess
import sys

import pytest

_SUCCESSFUL_RESULTS = (
    "quality=success",
    "unit_tests=success",
    "real_ha_tests=success",
    "release_validation=success",
)


def _run_aggregate(*results: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "scripts.ci_job_aggregate", *results],
        check=False,
        capture_output=True,
        text=True,
    )


def test_aggregate_command_accepts_all_successful_dependencies() -> None:
    result = _run_aggregate(*_SUCCESSFUL_RESULTS)

    assert result.returncode == 0
    assert result.stdout.strip() == "All CI jobs passed."
    assert not result.stderr


@pytest.mark.parametrize("outcome", ["failure", "cancelled", "skipped", ""])
def test_aggregate_command_rejects_unsuccessful_or_empty_dependency(
    outcome: str,
) -> None:
    results = (*_SUCCESSFUL_RESULTS[:-1], f"release_validation={outcome}")

    result = _run_aggregate(*results)

    assert result.returncode == 1
    assert "release_validation=" in result.stderr
    assert not result.stdout


def test_aggregate_command_rejects_missing_dependency_result() -> None:
    result = _run_aggregate(*_SUCCESSFUL_RESULTS[:-1])

    assert result.returncode == 1
    assert "Missing CI job results: release_validation" in result.stderr


def test_aggregate_command_rejects_duplicate_dependency_result() -> None:
    result = _run_aggregate(*_SUCCESSFUL_RESULTS, "quality=success")

    assert result.returncode == 1
    assert "Duplicate CI job result: quality" in result.stderr
