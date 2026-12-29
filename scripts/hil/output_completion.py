"""Completion and interruption handling for output scenario suites."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from .api import HAAPIError, HAClient
from .discovery import Device
from .interaction import present
from .output_restoration import _restore_output_state
from .scenarios import Scenario
from .suite_runtime import SuiteServices
from .storage import run_root


def _finish_output_suite(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    scenario: Scenario,
    output_dir: Path,
    run_id: str,
    steps: list[dict[str, Any]],
    entry_id: str,
    services: SuiteServices,
    checkpoint: Any,
) -> int:
    if (
        _restore_output_state(
            api,
            args,
            device,
            scenario,
            output_dir,
            run_id,
            steps,
            entry_id,
            services,
            checkpoint,
        )
        == 2
    ):
        return 2
    restoration_passed = bool(steps and steps[-1].get("cleanup_outcome") == "pass")
    if (len(steps) < len(scenario.steps) and not restoration_passed) or (
        steps and steps[-1].get("outcome") != "pass"
    ):
        if not restoration_passed:
            present(
                "Check the output physically and restore its intended state manually if needed."
            )
    present("Private scenario results saved to:", run_root(output_dir))
    return (
        0
        if len(steps) == len(scenario.steps)
        and all(s.get("outcome") == "pass" for s in steps)
        else 2
    )


def finish_interrupted_output_suite(
    ex: HAAPIError | OSError | EOFError | KeyboardInterrupt,
    steps: list[dict[str, Any]],
) -> int:
    """Report an interrupted suite when a command may have changed an output."""
    if not any(step.get("service_attempted") is True for step in steps):
        raise ex

    if isinstance(ex, HAAPIError):
        cause = str(ex)
    elif isinstance(ex, (EOFError, KeyboardInterrupt)):
        cause = "interrupted by the operator"
    else:
        cause = "local output evidence could not be saved"

    present("Output scenario stopped because progress could not be saved:", cause)
    if steps and steps[-1].get("reason"):
        present("Last step:", steps[-1]["reason"])
    present(
        "The output may not be in its original state. Check the station and restore it manually."
    )
    return 2
