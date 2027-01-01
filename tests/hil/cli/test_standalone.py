"""Startup and timeout-contract checks for the independently installable HIL CLI."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

from custom_components.allpowers_ble.const import MAX_STALE_TIMEOUT, WRITE_TIMEOUT
from scripts.hil.api import (
    API_TIMEOUT,
    HIL_EXECUTE_TIMEOUT,
    HIL_MAX_STALE_TIMEOUT,
    HIL_WRITE_TIMEOUT,
)
from custom_components.allpowers_ble.device_client.constants import (
    OUTPUT_CONFIRMATION_TIMEOUT,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


def test_cli_help_starts_without_site_packages() -> None:
    """A real interpreter subprocess must not depend on HA test stubs."""
    for args in (("--help",), ("doctor", "--help"), ("onboard", "--help")):
        result = subprocess.run(
            [sys.executable, "-S", "-m", "scripts.hil", *args],
            cwd=REPOSITORY_ROOT,
            capture_output=True,
            check=False,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, result.stderr
        assert "usage:" in result.stdout.lower()


@pytest.mark.parametrize(
    "module",
    (
        "scripts.hil._cli.preflight",
        "scripts.hil._cli.capture",
        "scripts.hil._cli.import_review",
        "scripts.hil._cli.suites",
        "scripts.hil._review.bronze",
        "scripts.hil._review.tier",
        "scripts.hil._review.wizard.tier",
        "scripts.hil._api.transport",
        "scripts.hil._api.websocket",
        "scripts.hil._onboard.step_assessment",
        "scripts.hil._soak.recording",
        "scripts.hil._tiers.execution",
        "scripts.hil._tiers.reviews",
    ),
)
def test_extracted_cli_and_review_modules_import_first(module: str) -> None:
    """Extracted implementation modules import in a fresh interpreter."""
    result = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        check=False,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_cli_module_entrypoint_starts_in_fresh_interpreter() -> None:
    """Direct CLI invocation defines its parser before dispatching main."""
    result = subprocess.run(
        [sys.executable, "-m", "scripts.hil.cli", "--help"],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        check=False,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout.lower()


def test_doctor_reaches_preflight_without_site_packages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Doctor handles missing connection settings after isolated startup."""
    monkeypatch.setenv("HA_HIL_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("HA_HIL_TOKEN", "dummy-test-token")
    env = os.environ.copy()
    env.pop("HA_HIL_URL", None)
    env.pop("HA_HIL_TOKEN", None)

    result = subprocess.run(
        [
            sys.executable,
            "-S",
            "-m",
            "scripts.hil",
            "doctor",
            "--device",
            "1",
            "--route",
            "local_adapter",
            "--non-interactive",
        ],
        cwd=REPOSITORY_ROOT,
        env=env,
        capture_output=True,
        check=False,
        text=True,
        timeout=15,
    )
    assert result.returncode == 2
    assert "HIL preflight failed: Set --ha-url or HA_HIL_URL" in result.stderr


def test_standalone_timeout_tracks_integration_bounds() -> None:
    """The duplicated standalone bounds stay no shorter than integration limits."""
    assert HIL_MAX_STALE_TIMEOUT >= MAX_STALE_TIMEOUT
    assert HIL_WRITE_TIMEOUT >= WRITE_TIMEOUT
    assert HIL_EXECUTE_TIMEOUT >= API_TIMEOUT + MAX_STALE_TIMEOUT + WRITE_TIMEOUT + 5
    assert HIL_EXECUTE_TIMEOUT >= (
        API_TIMEOUT + OUTPUT_CONFIRMATION_TIMEOUT + WRITE_TIMEOUT + 5
    )
    assert HIL_EXECUTE_TIMEOUT >= 327


def test_api_lazy_websocket_compatibility_imports_in_fresh_interpreter() -> None:
    """The historical API facade continues to expose its lazy websocket type."""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from scripts.hil.api import AuthenticatedWebSocketSession; "
            "assert AuthenticatedWebSocketSession.__name__ == "
            "'AuthenticatedWebSocketSession'",
        ],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        check=False,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
