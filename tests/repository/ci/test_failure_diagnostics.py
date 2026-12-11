"""Behavioral coverage for evidence-based CI phase summaries."""

from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys

import yaml
import pytest

from scripts.repository.ci.failure_diagnostics import (
    CI_JOBS,
    PREPARATION_STEPS,
    main,
    render_ci_summary,
    render_preparation_summary,
)


def _successful_preparation() -> dict[str, str]:
    return {key: "success" for key, _, _ in PREPARATION_STEPS}


def _junit(path: Path, result: str, message: str, text: str) -> Path:
    path.write_text(
        "<testsuites><testsuite><testcase classname='tests.homeassistant.test_demo' "
        f"name='test_device_{result}'><{result} message='{message}'>{text}</{result}>"
        "</testcase></testsuite></testsuites>",
        encoding="utf-8",
    )
    return path


def _passing_junit(path: Path) -> Path:
    path.write_text(
        '<testsuites tests="1" failures="0" errors="0">'
        '<testsuite tests="1" failures="0" errors="0">'
        '<testcase classname="tests._config_flow.test_flow" name="test_flow"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    return path


def test_dependency_preparation_failure_blocks_tests_without_calling_them_failures() -> (
    None
):
    outcomes = _successful_preparation()
    outcomes.update(
        sync_requirements="failure",
        install_test_requirements="skipped",
        pre_commit="skipped",
        validate_generated="skipped",
        fake_tests="skipped",
        real_ha_tests="skipped",
        confirm_paths="skipped",
        mint_token="skipped",
        publish_upgrade="skipped",
    )

    summary = "\n".join(
        render_preparation_summary(outcomes, run_url="https://example/run")
    )

    assert "`managed-dependency-preparation` — **failed**" in summary
    assert "`simulated-unit-transport` — **blocked / not run**" in summary
    assert "`real-ha-lifecycle` — **blocked / not run**" in summary
    assert "functional test failure" not in summary
    assert "https://example/run" in summary


def test_ordinary_ci_dependency_failure_marks_test_step_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary_path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    monkeypatch.setenv("GITHUB_RUN_URL", "https://example/run")
    for phase in (
        "checkout",
        "python",
        "uv",
        "sync_policy",
        "tests",
        "cleanup",
        "repository_validation",
    ):
        monkeypatch.setenv(f"CI_PHASE_{phase.upper()}", "skipped")
    monkeypatch.setenv("CI_PHASE_DEPENDENCIES", "failure")

    assert main("real_ha_tests") == 0
    summary = summary_path.read_text(encoding="utf-8")

    assert "`dependencies` — **failed** (`failure`)" in summary
    assert "`tests` — **blocked / not run** (`skipped`)" in summary


def test_multiple_junit_failure_phases_are_all_reported(tmp_path: Path) -> None:
    report = tmp_path / "mixed.xml"
    report.write_text(
        "<testsuite><testcase classname='test_a' name='test_setup'><error "
        "message='failed on setup with password=secret'/></testcase>"
        "<testcase classname='test_b' name='test_call[param-secret]'><failure "
        "message='assertion'/></testcase></testsuite>",
        encoding="utf-8",
    )
    outcomes = _successful_preparation()
    outcomes.update(real_ha_tests="failure")
    summary = "\n".join(
        render_preparation_summary(outcomes, run_url="run", real_ha_junit=report)
    )

    assert "multiple-test-failure-phases" in summary
    assert "test-fixture-setup-or-teardown-error" in summary
    assert "executed-test-failure" in summary
    assert "secret" not in summary


def test_failed_pytest_step_with_valid_clean_junit_is_not_called_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary_path = tmp_path / "summary.md"
    report = _passing_junit(tmp_path / "junit.xml")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    monkeypatch.setenv("GITHUB_RUN_URL", "https://example/run")
    for phase in (
        "checkout",
        "python",
        "uv",
        "dependencies",
        "sync_policy",
        "cleanup",
        "repository_validation",
    ):
        monkeypatch.setenv(f"CI_PHASE_{phase.upper()}", "success")
    monkeypatch.setenv("CI_PHASE_TESTS", "failure")
    monkeypatch.setenv("CI_JUNIT", str(report))

    assert main("real_ha_tests") == 0
    summary = summary_path.read_text(encoding="utf-8")

    assert "Pytest step failed" in summary
    assert "valid JUnit records no testcase failure" in summary
    assert "missing or malformed" not in summary


@pytest.mark.parametrize("report_contents", [None, "<testsuites>"])
def test_missing_or_malformed_junit_is_reported_as_unavailable(
    report_contents: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = tmp_path / "junit.xml"
    if report_contents is not None:
        report.write_text(report_contents, encoding="utf-8")
    summary_path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    monkeypatch.setenv("GITHUB_RUN_URL", "https://example/run")
    monkeypatch.setenv("CI_PHASE_TESTS", "failure")
    monkeypatch.setenv("CI_JUNIT", str(report))

    assert main("real_ha_tests") == 0
    summary = summary_path.read_text(encoding="utf-8")

    assert "JUnit report unavailable" in summary
    assert "valid JUnit records no testcase failure" not in summary


def test_dependency_conflict_is_reported_as_resolution_and_environment_failure_blocks_tests() -> (
    None
):
    outcomes = _successful_preparation()
    outcomes.update(
        create_environment="failure",
        resolve_ha="skipped",
        resolve_fixture="skipped",
        sync_requirements="skipped",
        install_test_requirements="skipped",
        pre_commit="skipped",
        validate_generated="skipped",
        fake_tests="skipped",
        real_ha_tests="skipped",
        confirm_paths="skipped",
        mint_token="skipped",
        publish_upgrade="skipped",
    )

    environment_summary = "\n".join(render_preparation_summary(outcomes, run_url="run"))
    assert "`runner-setup` — **failed**" in environment_summary
    assert "`ha-package-resolution` — **blocked / not run**" in environment_summary
    assert (
        "`official-fixture-resolution` — **blocked / not run**" in environment_summary
    )
    assert "`real-ha-lifecycle` — **blocked / not run**" in environment_summary

    outcomes = _successful_preparation()
    outcomes.update(
        install_test_requirements="failure",
        pre_commit="skipped",
        validate_generated="skipped",
        fake_tests="skipped",
        real_ha_tests="skipped",
        confirm_paths="skipped",
        mint_token="skipped",
        publish_upgrade="skipped",
    )
    conflict_summary = "\n".join(render_preparation_summary(outcomes, run_url="run"))
    assert "`managed-dependency-preparation` — **passed**" in conflict_summary
    assert "`dependency-and-policy-validation` — **failed**" in conflict_summary
    assert "`simulated-unit-transport` — **blocked / not run**" in conflict_summary


def test_preparation_summary_identifies_selected_release_and_runner_python() -> None:
    summary = "\n".join(
        render_preparation_summary(
            _successful_preparation(),
            run_url="run",
            ha_version="2026.11.3",
            python_version="3.14.2",
        )
    )

    assert "Selected HA release: `2026.11.3`" in summary
    assert "Runner Python: `3.14.2`" in summary


def test_preparation_summary_sanitizes_invalid_version_inputs() -> None:
    summary = "\n".join(
        render_preparation_summary(
            _successful_preparation(),
            run_url="run",
            ha_version="2026.11.3\n## forged",
            python_version="unknown",
        )
    )

    assert "Selected HA release: `invalid input`" in summary
    assert "Runner Python: `unavailable`" in summary
    assert "forged" not in summary


@pytest.mark.parametrize(
    ("failed_step", "failed_phase", "blocked_phase", "passed_phase"),
    [
        (
            "resolve_ha",
            "ha-package-resolution",
            "official-fixture-resolution",
            None,
        ),
        (
            "resolve_fixture",
            "official-fixture-resolution",
            "managed-dependency-preparation",
            "ha-package-resolution",
        ),
    ],
)
def test_preparation_entrypoint_reports_resolution_failures_and_blocks_later_phases(
    failed_step: str,
    failed_phase: str,
    blocked_phase: str,
    passed_phase: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failure_index = next(
        index
        for index, (key, _, _) in enumerate(PREPARATION_STEPS)
        if key == failed_step
    )
    for index, (key, _, _) in enumerate(PREPARATION_STEPS):
        outcome = (
            "success"
            if index < failure_index
            else "failure"
            if index == failure_index
            else "skipped"
        )
        monkeypatch.setenv(f"UPGRADE_STEP_{key.upper()}", outcome)
    summary_path = tmp_path / "preparation.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    monkeypatch.setenv("GITHUB_RUN_URL", "https://example/run")
    monkeypatch.setenv("UPGRADE_HA_VERSION", "2026.11.3")
    monkeypatch.setenv("UPGRADE_PYTHON_VERSION", "3.14.10")

    assert main("preparation") == 0
    summary = summary_path.read_text(encoding="utf-8")

    assert f"`{failed_phase}` — **failed**" in summary
    assert f"`{blocked_phase}` — **blocked / not run**" in summary
    assert "`dependency-and-policy-validation` — **blocked / not run**" in summary
    assert "`simulated-unit-transport` — **blocked / not run**" in summary
    assert "`real-ha-lifecycle` — **blocked / not run**" in summary
    assert "do not infer a root cause" in summary
    assert "is not installed" not in summary
    assert "requires Python" not in summary
    if passed_phase is not None:
        assert f"`{passed_phase}` — **passed**" in summary


def test_collection_error_is_distinguished_from_an_executed_real_ha_failure(
    tmp_path: Path,
) -> None:
    collection_report = _junit(
        tmp_path / "collection.xml",
        "error",
        "collection failure",
        "ModuleNotFoundError while importing test module",
    )
    outcomes = _successful_preparation()
    outcomes.update(
        real_ha_tests="failure",
        confirm_paths="skipped",
        mint_token="skipped",
        publish_upgrade="skipped",
    )

    collection_summary = "\n".join(
        render_preparation_summary(
            outcomes, run_url="run", real_ha_junit=collection_report
        )
    )
    assert "Observed `test-collection`" in collection_summary
    assert "tests.homeassistant.test_demo::test_device_error" in collection_summary

    assertion_report = _junit(
        tmp_path / "assertion.xml", "failure", "assertion", "expected value"
    )
    assertion_summary = "\n".join(
        render_preparation_summary(
            outcomes, run_url="run", real_ha_junit=assertion_report
        )
    )
    assert "Observed `executed-test-failure`" in assertion_summary
    assert "tests.homeassistant.test_demo::test_device_failure" in assertion_summary


def test_unknown_outcomes_remain_unknown_and_ci_job_failures_do_not_guess_causes() -> (
    None
):
    outcomes = _successful_preparation()
    outcomes["resolve_fixture"] = "unexpected"
    summary = "\n".join(render_preparation_summary(outcomes, run_url="run"))
    assert (
        "`official-fixture-resolution` — **unknown / not reported**: Resolve matching"
        " official pytest-homeassistant fixture (`unknown`)."
    ) in summary

    ci_outcomes = {key: "success" for key, _ in CI_JOBS}
    ci_outcomes.update(unit_tests="failure", real_ha_tests="skipped")
    ci_summary = "\n".join(render_ci_summary(ci_outcomes, run_url="run"))
    assert (
        "`ci-unit-transport` — **failed; inspect the job's first failed step**"
        in ci_summary
    )
    assert "`ci-real-ha-lifecycle` — **blocked / not run**" in ci_summary
    assert (
        "does not guess whether its cause was setup, collection, analysis, or behavior"
        in ci_summary
    )


def test_workflows_wire_always_run_summaries_before_existing_failure_gates() -> None:
    root = Path(__file__).resolve().parents[3]
    preparation = yaml.safe_load(
        (root / ".github/workflows/prepare-ha-upgrade.yml").read_text(encoding="utf-8")
    )["jobs"]["prepare"]["steps"]
    preparation_by_id = {step.get("id"): step for step in preparation}
    summary_index = next(
        index
        for index, step in enumerate(preparation)
        if step.get("name") == "Summarize preparation phases"
    )
    summary = preparation[summary_index]
    assert summary["if"] == "always()"
    step_ids = [step["id"] for step in preparation if step.get("id")]
    assert len(step_ids) == len(set(step_ids))
    step_id_aliases = {"record_source": "tested-base", "mint_token": "app-token"}
    assert {step_id_aliases.get(key, key) for key, _, _ in PREPARATION_STEPS} <= set(
        step_ids
    )
    assert all(
        f"UPGRADE_STEP_{key.upper()}" in summary["env"]
        for key, _, _ in PREPARATION_STEPS
    )
    assert "--junitxml=" in preparation_by_id["fake_tests"]["run"]
    assert "--junitxml=" in preparation_by_id["real_ha_tests"]["run"]
    assert '"homeassistant==${HA_VERSION}"' in preparation_by_id["resolve_ha"]["run"]
    assert (
        '"pytest-homeassistant[bluetooth]==${HA_VERSION}"'
        in preparation_by_id["resolve_fixture"]["run"]
    )
    assert (
        '"homeassistant==${HA_VERSION}"' in preparation_by_id["resolve_fixture"]["run"]
    )
    assert (
        step_ids.index("resolve_ha")
        < step_ids.index("resolve_fixture")
        < step_ids.index("sync_requirements")
        < step_ids.index("install_test_requirements")
    )
    assert (
        summary["env"]["UPGRADE_STEP_RESOLVE_HA"] == "${{ steps.resolve_ha.outcome }}"
    )
    assert (
        summary["env"]["UPGRADE_STEP_RESOLVE_FIXTURE"]
        == "${{ steps.resolve_fixture.outcome }}"
    )
    environment_command = preparation_by_id["create_environment"]["run"]
    assert 'uv venv --python "$(command -v python)" .venv' in environment_command
    assert (
        'echo "python-version=$python_version" >> "$GITHUB_OUTPUT"'
        in environment_command
    )
    assert "UPGRADE_HA_VERSION" in summary["env"]
    assert (
        summary["env"]["UPGRADE_PYTHON_VERSION"]
        == "${{ steps.create_environment.outputs.python-version }}"
    )
    assert summary_index > next(
        index
        for index, step in enumerate(preparation)
        if step.get("id") == "publish_upgrade"
    )

    ci = yaml.safe_load((root / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    aggregate = ci["jobs"]["quality_aggregate"]["steps"]
    ci_summary_index = next(
        index
        for index, step in enumerate(aggregate)
        if step.get("name") == "Summarize required CI lanes"
    )
    gate_index = next(
        index
        for index, step in enumerate(aggregate)
        if step.get("name") == "Require every CI job to succeed"
    )
    assert aggregate[ci_summary_index]["if"] == "always()"
    assert ci_summary_index > gate_index
    assert aggregate[gate_index]["run"].startswith("python -m scripts.ci_job_aggregate")
    assert aggregate[-1]["name"] == "Summarize coverage aggregation phases"
    assert aggregate[-1]["if"] == "always()"

    phase_contracts = {
        "quality": {
            "dependencies",
            "sync_policy",
            "pre_commit",
            "repository_policy",
            "mypy",
            "pylint",
            "audit_artifact",
        },
        "short_validation": {
            "dependencies",
            "sync_policy",
            "protocol_safety",
            "config_flow_tests",
        },
        "unit_tests": {"dependencies", "sync_policy", "tests", "results_artifact"},
        "real_ha_tests": {
            "dependencies",
            "sync_policy",
            "tests",
            "repository_validation",
        },
        "release_validation": {
            "dependencies",
            "sync_policy",
            "build",
            "release_artifact",
        },
    }
    for job_name, required_phases in phase_contracts.items():
        steps = ci["jobs"][job_name]["steps"]
        summary_step = steps[-1]
        assert summary_step["if"] == "always()"
        assert summary_step["run"].endswith(f"failure_diagnostics {job_name}")
        assert required_phases <= {
            key.removeprefix("CI_PHASE_").lower()
            for key in summary_step["env"]
            if key.startswith("CI_PHASE_")
        }


def test_ci_entrypoint_appends_lane_summary_without_changing_job_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary_path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    monkeypatch.setenv("GITHUB_RUN_URL", "https://example/run")
    for key, _ in CI_JOBS:
        monkeypatch.setenv(f"CI_JOB_{key.upper()}", "success")
    monkeypatch.setenv("CI_JOB_REAL_HA_TESTS", "failure")

    assert main("ci") == 0
    summary = summary_path.read_text(encoding="utf-8")
    assert (
        "`ci-real-ha-lifecycle` — **failed; inspect the job's first failed step**"
        in summary
    )
    assert "https://example/run" in summary


@pytest.mark.parametrize(
    ("scenario", "expected_phase", "expected_returncode"),
    [
        (
            "from pathlib import Path\nPath('body-ran').write_text('yes')\n"
            "def test_body(): pass\nraise ImportError('broken collection')\n",
            "test-collection",
            2,
        ),
        (
            "import pytest\nfrom pathlib import Path\n"
            "@pytest.fixture\ndef broken(): raise RuntimeError('fixture setup secret')\n"
            "def test_body(broken): Path('body-ran').write_text('yes')\n",
            "test-fixture-setup-or-teardown-error",
            1,
        ),
        ("def test_body(): assert False\n", "executed-test-failure", 1),
    ],
)
def test_actual_pytest_junit_phases_reach_summary_entrypoint(
    scenario: str,
    expected_phase: str,
    expected_returncode: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Generated JUnit distinguishes collection, fixture setup, and call failures."""
    test_file = tmp_path / "test_observed.py"
    test_file.write_text(scenario, encoding="utf-8")
    report = tmp_path / "junit.xml"
    base = tmp_path / "basetemp"
    cache = tmp_path / "cache"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(test_file),
            f"--junitxml={report}",
            f"--basetemp={base}",
            "-o",
            f"cache_dir={cache}",
            "-q",
        ],
        check=False,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        },
    )
    try:
        assert completed.returncode == expected_returncode, (
            completed.stdout + completed.stderr
        )
        if expected_phase == "test-fixture-setup-or-teardown-error":
            assert not (tmp_path / "body-ran").exists()
        if expected_phase == "executed-test-failure":
            assert "assert False" in report.read_text(encoding="utf-8")

        summary_path = tmp_path / "summary.md"
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
        monkeypatch.setenv("GITHUB_RUN_URL", "https://example/run")
        for key, _, _ in PREPARATION_STEPS:
            monkeypatch.setenv(f"UPGRADE_STEP_{key.upper()}", "success")
        monkeypatch.setenv("UPGRADE_STEP_REAL_HA_TESTS", "failure")
        monkeypatch.setenv("UPGRADE_REAL_HA_JUNIT", str(report))

        assert main("preparation") == 0
        summary = summary_path.read_text(encoding="utf-8")
        assert f"Observed `{expected_phase}`" in summary
        assert "fixture setup secret" not in summary
    finally:
        import shutil

        for disposable in (base, cache):
            if disposable.exists():
                shutil.rmtree(disposable)
