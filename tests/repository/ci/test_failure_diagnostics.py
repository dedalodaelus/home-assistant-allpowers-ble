"""Behavioral coverage for evidence-based CI phase summaries."""

from __future__ import annotations

from pathlib import Path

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


def test_dependency_conflict_is_reported_as_resolution_and_environment_failure_blocks_tests() -> (
    None
):
    outcomes = _successful_preparation()
    outcomes.update(
        create_environment="failure",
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
    assert "`dependency-resolution` — **blocked / not run**" in environment_summary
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
    assert "`dependency-resolution` — **failed**" in conflict_summary
    assert "`simulated-unit-transport` — **blocked / not run**" in conflict_summary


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
        "`dependency-resolution` — **unknown / not reported**: Resolve Home Assistant"
        " and official pytest fixture (`unknown`)."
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
