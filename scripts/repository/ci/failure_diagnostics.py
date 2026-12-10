"""Render concise, evidence-based diagnostics for Home Assistant upgrade CI."""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Literal
import xml.etree.ElementTree as ET

PREPARATION_STEPS = (
    ("checkout", "runner-setup", "Check out trusted devel code"),
    ("record_source", "preparation-inputs", "Record source revision"),
    ("validate_version", "preparation-inputs", "Validate selected HA release"),
    ("setup_python", "runner-setup", "Set up Python"),
    ("setup_uv", "runner-setup", "Set up uv"),
    ("create_environment", "runner-setup", "Create isolated Python environment"),
    (
        "resolve_ha",
        "ha-package-resolution",
        "Resolve selected Home Assistant release on runner Python",
    ),
    (
        "resolve_fixture",
        "official-fixture-resolution",
        "Resolve matching official pytest-homeassistant fixture",
    ),
    (
        "sync_requirements",
        "managed-dependency-preparation",
        "Synchronize coordinated requirements",
    ),
    (
        "install_test_requirements",
        "dependency-and-policy-validation",
        "Install, resolve, and validate the selected test stack",
    ),
    ("pre_commit", "static-analysis", "Run pre-commit hooks"),
    ("validate_generated", "static-analysis", "Validate generated upgrade"),
    ("fake_tests", "simulated-unit-transport", "Run fake HA/BLE tests"),
    ("real_ha_tests", "real-ha-lifecycle", "Run real Home Assistant tests"),
    (
        "confirm_paths",
        "prepared-change-validation",
        "Confirm coordinated upgrade paths",
    ),
    ("mint_token", "publication-credentials", "Mint scoped publication token"),
    ("publish_upgrade", "upgrade-publication", "Create or update upgrade PR"),
)

CI_JOBS = (
    ("quality", "ci-quality"),
    ("short_validation", "ci-short-validation"),
    ("unit_tests", "ci-unit-transport"),
    ("real_ha_tests", "ci-real-ha-lifecycle"),
    ("release_validation", "ci-release-validation"),
)
JOB_PHASES = {
    "quality": (
        "checkout",
        "python",
        "uv",
        "dependencies",
        "sync_policy",
        "structural_audit",
        "audit_summary",
        "pre_commit",
        "pre_commit_clean",
        "repository_policy",
        "ha_candidate_validation",
        "mypy",
        "pylint",
        "cleanup",
        "repository_validation",
        "audit_artifact",
    ),
    "short_validation": (
        "checkout",
        "python",
        "uv",
        "dependencies",
        "sync_policy",
        "merge_gate_tests",
        "protocol_safety",
        "config_flow_tests",
        "qualification",
        "cli_smoke",
        "cleanup",
        "repository_validation",
    ),
    "unit_tests": (
        "checkout",
        "python",
        "uv",
        "dependencies",
        "sync_policy",
        "tests",
        "results_artifact",
        "cleanup",
        "repository_validation",
    ),
    "real_ha_tests": (
        "checkout",
        "python",
        "uv",
        "dependencies",
        "sync_policy",
        "tests",
        "cleanup",
        "repository_validation",
    ),
    "release_validation": (
        "checkout",
        "python",
        "uv",
        "dependencies",
        "sync_policy",
        "cleanup",
        "build",
        "metadata",
        "smoke_test",
        "archive_layout",
        "release_artifact",
    ),
    "ci_aggregate": (
        "checkout",
        "python",
        "gate",
        "unit_results_artifact",
        "coverage",
        "coverage_artifact",
    ),
}

_VALID_OUTCOMES = {"success", "failure", "cancelled", "skipped"}
_COLLECTION_MARKERS = (
    "error collecting",
    "collection error",
    "collection failure",
    "importerror while importing",
)
_SETUP_MARKERS = (
    "failed on setup",
    "error at setup",
    "failed on teardown",
    "error at teardown",
)
_SAFE_NODEID = re.compile(r"[^A-Za-z0-9_./:[\]@=+-]")
_ReportEvidence = (
    tuple[str, str]
    | Literal[
        "no-test-failure-recorded",
        "report-unavailable",
        "failure-count-without-testcase-detail",
    ]
)


def _outcome(value: str | None) -> str:
    """Normalize an observed Actions outcome without inferring its cause."""
    if value in _VALID_OUTCOMES:
        return value
    return "unknown"


def _test_report(path: Path) -> _ReportEvidence:
    """Classify JUnit availability and any recorded failure evidence."""
    if not path.is_file():
        return "report-unavailable"
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError, OSError:
        return "report-unavailable"

    observed: list[tuple[str, str]] = []
    for case in root.iter("testcase"):
        error = case.find("error")
        failure = case.find("failure")
        results = [(error, True), (failure, False)]
        results = [
            (result, is_error) for result, is_error in results if result is not None
        ]
        if not results:
            continue
        identity = "::".join(
            part
            for part in (
                case.attrib.get("classname", ""),
                case.attrib.get("name", "").split("[", maxsplit=1)[0],
            )
            if part
        )
        safe_identity = _SAFE_NODEID.sub("?", identity)[:160]
        for result, is_error in results:
            assert result is not None
            diagnostic = " ".join(
                (result.attrib.get("message", ""), result.text or "")
            ).lower()
            if not is_error:
                phase = "executed-test-failure"
            elif any(marker in diagnostic for marker in _COLLECTION_MARKERS):
                phase = "test-collection"
            elif any(marker in diagnostic for marker in _SETUP_MARKERS):
                phase = "test-fixture-setup-or-teardown-error"
            else:
                phase = "test-infrastructure-error"
            observed.append((phase, safe_identity or "test reference unavailable"))

    if not observed:
        for suite in root.iter():
            if suite.tag not in {"testsuite", "testsuites"}:
                continue
            try:
                has_failure_count = any(
                    int(suite.attrib.get(key, "0")) > 0
                    for key in ("failures", "errors")
                )
            except ValueError:
                return "report-unavailable"
            if has_failure_count:
                return "failure-count-without-testcase-detail"
        return "no-test-failure-recorded"
    phases = {phase for phase, _ in observed}
    if len(phases) == 1:
        return observed[0]
    return "multiple-test-failure-phases", ", ".join(
        sorted({phase for phase, _ in observed})
    )


def _write_summary(path: str | None, lines: list[str]) -> None:
    """Append a summary when running under Actions; otherwise print it."""
    message = "\n".join(lines) + "\n"
    if path:
        with Path(path).open("a", encoding="utf-8") as summary:
            summary.write(message)
    else:
        print(message, end="")


def render_preparation_summary(
    outcomes: dict[str, str],
    *,
    run_url: str,
    ha_version: str | None = None,
    python_version: str | None = None,
    fake_junit: Path | None = None,
    real_ha_junit: Path | None = None,
) -> list[str]:
    """Summarize explicit workflow-step outcomes and available pytest evidence."""
    rows = ["## HA upgrade preparation diagnostics", ""]
    if ha_version is not None:
        safe_ha_version = (
            ha_version
            if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", ha_version)
            else "invalid input"
        )
        rows.append(f"- Selected HA release: `{safe_ha_version}`.")
    if python_version is not None:
        safe_python_version = (
            python_version
            if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", python_version)
            else "unavailable"
        )
        rows.append(f"- Runner Python: `{safe_python_version}`.")
    if ha_version is not None or python_version is not None:
        rows.append("")
    failed = False
    all_successful = True
    for key, phase, label in PREPARATION_STEPS:
        outcome = _outcome(outcomes.get(key))
        all_successful = all_successful and outcome == "success"
        if outcome == "success":
            status = "passed"
        elif outcome == "failure":
            status = "failed"
            failed = True
        elif outcome in {"skipped", "cancelled"}:
            status = "blocked / not run" if failed else "not run"
        else:
            status = "unknown / not reported"
        rows.append(f"- `{phase}` — **{status}**: {label} (`{outcome}`).")

        report_path = {
            "fake_tests": fake_junit,
            "real_ha_tests": real_ha_junit,
        }.get(key)
        if outcome == "failure" and report_path is not None:
            evidence = _test_report(report_path)
            if isinstance(evidence, tuple):
                test_phase, identity = evidence
                rows.append(f"  - Observed `{test_phase}`: `{identity}`.")
            elif evidence == "no-test-failure-recorded":
                rows.append(
                    "  - The valid JUnit report records no testcase failure; inspect the original workflow logs for the failed step."
                )
            elif evidence == "failure-count-without-testcase-detail":
                rows.append(
                    "  - JUnit failure counts are present without testcase detail; inspect the original workflow logs."
                )
            else:
                rows.append(
                    "  - JUnit detail unavailable; the report is missing or malformed."
                )

    rows.extend(
        [
            "",
            "Use the workflow run for the original step logs; the phase labels describe observed step outcomes and do not infer a root cause.",
            f"[Open workflow run]({run_url})",
        ]
    )
    if all_successful:
        rows.insert(1, "Preparation steps completed successfully.")
    return rows


def render_ci_summary(outcomes: dict[str, str], *, run_url: str) -> list[str]:
    """Report required CI job lanes while leaving within-job causes unknown."""
    rows = ["## CI lane diagnostics", ""]
    failed = False
    for key, phase in CI_JOBS:
        outcome = _outcome(outcomes.get(key))
        if outcome == "success":
            status = "passed"
        elif outcome == "failure":
            status = "failed; inspect the job's first failed step"
            failed = True
        elif outcome in {"skipped", "cancelled"}:
            status = "blocked / not run"
        else:
            status = "unknown / not reported"
        rows.append(f"- `{phase}` — **{status}** (`{outcome}`).")
    rows.extend(
        [
            "",
            "A failed lane identifies the observed job only; this summary does not guess whether its cause was setup, collection, analysis, or behavior.",
            f"[Open workflow run and job logs]({run_url})",
        ]
    )
    if not failed:
        rows.insert(1, "No required CI job reported a failure.")
    return rows


def render_job_summary(
    job: str,
    outcomes: dict[str, str],
    *,
    run_url: str,
    junit: Path | None = None,
    shard: str = "",
) -> list[str]:
    """Report observed steps in one required job and mark downstream work blocked."""
    phases = JOB_PHASES[job]
    rows = [f"## {job.replace('_', ' ').title()} step diagnostics", ""]
    failed = False
    for phase in phases:
        outcome = _outcome(outcomes.get(phase))
        if outcome == "success":
            status = "passed"
        elif outcome == "failure":
            status = "failed"
            failed = True
        elif outcome in {"skipped", "cancelled"}:
            status = "blocked / not run" if failed else "not run"
        else:
            status = "unknown / not reported"
        rows.append(f"- `{phase}` — **{status}** (`{outcome}`).")
        if (
            phase in {"tests", "config_flow_tests"}
            and outcome == "failure"
            and junit is not None
        ):
            evidence = _test_report(junit)
            suffix = f" ({shard})" if shard else ""
            if isinstance(evidence, tuple):
                observed, identity = evidence
                rows.append(f"  - Observed `{observed}`{suffix}: `{identity}`.")
            elif evidence == "no-test-failure-recorded":
                rows.append(
                    f"  - Pytest step failed{suffix}, but valid JUnit records no testcase failure; inspect the original workflow logs."
                )
            elif evidence == "failure-count-without-testcase-detail":
                rows.append(
                    f"  - JUnit failure counts have no testcase detail{suffix}; inspect the original workflow logs."
                )
            else:
                rows.append(
                    f"  - JUnit report unavailable{suffix}; it is missing or malformed."
                )
    rows.extend(["", f"[Open workflow run and job logs]({run_url})"])
    return rows


def main(kind: str) -> int:
    """Write the selected CI summary using outcomes supplied by Actions."""
    run_url = os.environ.get("GITHUB_RUN_URL", "")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if kind == "preparation":
        outcomes = {
            key: os.environ.get(f"UPGRADE_STEP_{key.upper()}", "")
            for key, _, _ in PREPARATION_STEPS
        }
        fake_junit = (
            Path(os.environ["UPGRADE_FAKE_JUNIT"])
            if os.environ.get("UPGRADE_FAKE_JUNIT")
            else None
        )
        real_junit = (
            Path(os.environ["UPGRADE_REAL_HA_JUNIT"])
            if os.environ.get("UPGRADE_REAL_HA_JUNIT")
            else None
        )
        lines = render_preparation_summary(
            outcomes,
            run_url=run_url,
            ha_version=os.environ.get("UPGRADE_HA_VERSION"),
            python_version=os.environ.get("UPGRADE_PYTHON_VERSION"),
            fake_junit=fake_junit,
            real_ha_junit=real_junit,
        )
    elif kind == "ci":
        outcomes = {
            key: os.environ.get(f"CI_JOB_{key.upper()}", "") for key, _ in CI_JOBS
        }
        lines = render_ci_summary(outcomes, run_url=run_url)
    elif kind in JOB_PHASES:
        outcomes = {
            phase: os.environ.get(f"CI_PHASE_{phase.upper()}", "")
            for phase in JOB_PHASES[kind]
        }
        junit = Path(os.environ["CI_JUNIT"]) if os.environ.get("CI_JUNIT") else None
        lines = render_job_summary(
            kind,
            outcomes,
            run_url=run_url,
            junit=junit,
            shard=os.environ.get("CI_SHARD", ""),
        )
    else:
        raise ValueError(f"Unknown diagnostics report kind: {kind}")
    _write_summary(summary_path, lines)
    return 0


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("preparation", "ci", *JOB_PHASES))
    raise SystemExit(main(parser.parse_args().kind))
