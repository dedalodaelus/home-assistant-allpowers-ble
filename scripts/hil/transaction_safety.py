"""Offline fake-GATT transaction-safety regression runner for the HIL CLI."""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from typing import Any
import xml.etree.ElementTree as ET

from .api import HAAPIError
from .storage import write_run, write_scenario_progress

_ROOT = Path(__file__).resolve().parents[2]
_REGRESSION_CASES = (
    (
        "tests/_client_logic/test_transactions.py",
        "test_transaction_notification_during_write",
    ),
    (
        "tests/_client_logic/test_transactions.py",
        "test_transaction_rejects_unconfirmed_dependent_write",
    ),
    (
        "tests/_client_logic/test_transactions.py",
        "test_sequential_output_commands_use_confirmed_snapshot",
    ),
    (
        "tests/_client_logic/test_transactions.py",
        "test_transaction_keepalive_rejects_pending_settings",
    ),
    (
        "tests/_client_logic/test_transactions.py",
        "test_automatic_keepalive_does_not_replay_pending_settings",
    ),
    (
        "tests/_client_logic/test_transactions.py",
        "test_transaction_failed_write_requires_new_telemetry",
    ),
    (
        "tests/_client_logic/test_transactions.py",
        "test_transaction_contradiction_during_write_revokes_convergence",
    ),
    (
        "tests/_client_logic/test_transactions.py",
        "test_transaction_pre_send_notification_is_not_confirmation",
    ),
    (
        "tests/_client_logic/test_transactions.py",
        "test_stale_status_notification_does_not_clear_pending_output_transaction",
    ),
    (
        "tests/_client_logic/test_transactions.py",
        "test_consecutive_output_commands_handle_delayed_and_duplicate_confirmations",
    ),
    (
        "tests/_client_logic/test_transactions.py",
        "test_transaction_deadline_starts_after_write_and_failed_write_blocks_group",
    ),
    (
        "tests/hil/capture/test_transactions.py",
        "test_transaction_evidence_distinguishes_submit_and_confirm",
    ),
    (
        "tests/hil/capture/test_transactions.py",
        "test_late_matching_status_cannot_resurrect_timed_out_transaction",
    ),
    (
        "tests/hil/capture/test_client_trace.py",
        "test_real_disconnect_records_one_terminal_pending_transaction",
    ),
    (
        "tests/hil/capture/test_transactions.py",
        "test_new_run_inherits_pending_transaction_without_replaying_tx",
    ),
)


def _test_results(
    report_path: Path,
) -> tuple[list[dict[str, Any]], int, int, int, int, set[str]]:
    """Extract only test names and counts; never persist runner output/tracebacks."""
    root = ET.parse(report_path).getroot()
    cases = root.findall(".//testcase")
    rows = []
    failures = 0
    errors = 0
    skipped = 0
    observed: set[str] = set()
    for case in cases:
        failed = case.find("failure") is not None
        errored = case.find("error") is not None
        was_skipped = case.find("skipped") is not None
        failures += int(failed)
        errors += int(errored)
        skipped += int(was_skipped)
        name = case.get("name", "unnamed")
        observed.add(name.split("[", 1)[0])
        safe_name = "".join(
            char if char.isalnum() or char in "_-" else "_" for char in name
        )
        digest = hashlib.sha256(name.encode()).hexdigest()[:8]
        row = {
            "step_id": f"case_{safe_name[:48]}_{digest}",
            "outcome": (
                "fail"
                if failed
                else "inconclusive"
                if errored or was_skipped
                else "pass"
            ),
            "test": name[:120],
        }
        detail = (
            case.find("failure")
            if failed
            else case.find("error")
            if errored
            else case.find("skipped")
        )
        if detail is not None:
            message = detail.get("message")
            if message:
                row["failure_summary"] = message[:240]
        rows.append(row)
    return rows, len(cases), failures, errors, skipped, observed


def execute_transaction_safety_simulation(output_root: Path) -> int:
    """Run selected deterministic fake-GATT tests without contacting hardware."""
    run_id = secrets.token_hex(8)
    timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
    output_dir = write_run(
        output_root,
        f"{timestamp}_{run_id}",
        {"evidence_mode": "simulation", "hardware_qualification": False},
        {"run_id": run_id, "route": "synthetic", "device": "synthetic"},
    )
    steps: list[dict[str, Any]] = []
    process_returncode: int | None = None
    total = failures = errors = skipped = 0
    observed_cases: set[str] = set()
    runner_problem: str | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="allpowers-hil-transaction-") as temp:
            report_path = Path(temp) / "junit.xml"
            expression = " or ".join(name for _, name in _REGRESSION_CASES)
            command = [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:homeassistant",
                "--junitxml",
                str(report_path),
                "-k",
                expression,
                *(str(_ROOT / file) for file, _ in _REGRESSION_CASES),
            ]
            result = subprocess.run(
                command,
                cwd=_ROOT,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            process_returncode = result.returncode
            if report_path.is_file():
                steps, total, failures, errors, skipped, observed_cases = _test_results(
                    report_path
                )
            else:
                runner_problem = (
                    "pytest did not produce JUnit output; install the optional "
                    "simulator dependencies with `python -m pip install "
                    "-r requirements_test.txt`"
                )
    except FileNotFoundError:
        runner_problem = (
            "pytest is unavailable; install the optional simulator dependencies "
            "with `python -m pip install -r requirements_test.txt`"
        )
    except subprocess.TimeoutExpired:
        runner_problem = "fake-GATT regression runner exceeded its 300-second limit"
    except ET.ParseError:
        runner_problem = "pytest produced invalid JUnit output"
    except OSError, subprocess.SubprocessError:
        runner_problem = (
            "fake-GATT regression runner could not start or complete; install the "
            "optional simulator dependencies with `python -m pip install "
            "-r requirements_test.txt`"
        )
    if runner_problem is not None:
        steps.append(
            {
                "step_id": "runner_unavailable",
                "outcome": "inconclusive",
                "reason": runner_problem,
            }
        )

    expected_cases = {name for _, name in _REGRESSION_CASES}
    missing_cases = sorted(expected_cases - observed_cases)
    if missing_cases:
        steps.append(
            {
                "step_id": "configured_case_coverage",
                "outcome": "inconclusive",
                "reason": "one or more configured regression cases did not run",
                "missing_cases": missing_cases,
            }
        )
    passed = (
        process_returncode == 0
        and runner_problem is None
        and total > 0
        and failures == 0
        and errors == 0
        and skipped == 0
        and not missing_cases
        and all(row["outcome"] == "pass" for row in steps)
    )
    if not steps:
        steps = [
            {
                "step_id": "runner_unavailable",
                "outcome": "inconclusive",
                "reason": "fake-GATT regression runner did not produce a report",
            }
        ]
    fingerprint = "0" * 64
    write_scenario_progress(
        output_dir,
        run_id,
        "transaction_safety_simulation",
        fingerprint,
        steps,
    )
    simulation_status = "fail" if failures > 0 else "pass" if passed else "inconclusive"
    report = {
        "schema_version": 1,
        "evidence_mode": "simulation",
        "hardware_qualification": False,
        "tests_run": total,
        "configured_cases": len(expected_cases),
        "missing_cases": missing_cases,
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
        "simulation_status": simulation_status,
        "qualification_status": "not_applicable",
        "steps": steps,
    }
    try:
        path = output_dir / "transaction-safety-simulation.json"
        path.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        path.chmod(0o600)
    except OSError as ex:
        raise HAAPIError("Unable to persist private transaction-safety report") from ex
    print(f"Transaction-safety fake-GATT simulation: {simulation_status}")
    print(
        f"Synthetic regression cases: {total}; failures: {failures}; "
        f"errors: {errors}; skipped: {skipped}"
    )
    if runner_problem is not None:
        print("Simulation unavailable:", runner_problem)
    elif failures > 0:
        print("Regression failures are listed in the private report.")
    elif errors > 0:
        print(
            "Runner/test dependency errors occurred; install optional simulator "
            "dependencies with `python -m pip install -r requirements_test.txt`."
        )
    elif skipped > 0 or missing_cases:
        print(
            "Simulation incomplete: configured regression cases were skipped or missing."
        )
    print("This run provides no hardware or integration qualification")
    print("Private report:", path)
    return 0 if simulation_status == "pass" else 2
