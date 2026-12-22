"""Protect CI's post-merge devel validation and PR evidence contracts."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from collections.abc import Callable

import pytest
import yaml

from scripts.repository.quality import validate_workflow_contracts


def _validate_ci_workflow(
    source: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    workflow_path = root / ".github/workflows/ci.yml"
    workflow_path.parent.mkdir(parents=True)
    workflow_path.write_text(source, encoding="utf-8")
    monkeypatch.setattr(validate_workflow_contracts, "ROOT", root)
    errors: list[str] = []
    validate_workflow_contracts._validate_ci_post_merge_contract(errors)
    return errors


def _mutate_ci_workflow(source: str, mutation: Callable[[dict[str, Any]], None]) -> str:
    workflow = yaml.load(source, Loader=yaml.BaseLoader)
    assert isinstance(workflow, dict)
    mutation(workflow)
    return yaml.dump(workflow, sort_keys=False)


def _config_flow_step(workflow: dict[str, Any]) -> dict[str, Any]:
    steps = workflow["jobs"]["short_validation"]["steps"]
    return next(step for step in steps if step.get("id") == "config_flow_tests")


def test_ci_contract_preserves_post_merge_jobs_and_pr_evidence() -> None:
    errors: list[str] = []

    validate_workflow_contracts._validate_ci_post_merge_contract(errors)

    assert errors == []


@pytest.mark.parametrize("branch", ["main", "devel"])
def test_ci_contract_rejects_missing_push_branch(
    branch: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    def remove_branch(workflow: dict[str, Any]) -> None:
        workflow["on"]["push"]["branches"].remove(branch)

    source = _mutate_ci_workflow(source, remove_branch)

    errors = _validate_ci_workflow(source, tmp_path, monkeypatch)

    assert "CI push trigger must include both main and devel branches" in errors


def test_ci_contract_rejects_removed_pull_request_trigger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    source = source.replace("  pull_request:\n", "  workflow_dispatch:\n", 1)

    errors = _validate_ci_workflow(source, tmp_path, monkeypatch)

    assert "CI workflow must retain its pull_request trigger" in errors


@pytest.mark.parametrize(
    "marker",
    [
        "evidence w=ci j=quality pr=${{ github.event.pull_request.number }}",
        "r=${{ github.repository }}",
        "b=${{ github.event.pull_request.base.sha }}",
        "h=${{ github.event.pull_request.head.sha }}",
        "s=${{ github.sha }}",
        "github.event_name == 'push'",
        "event=push branch={0}",
        "github.ref_name",
    ],
)
def test_ci_contract_rejects_missing_run_name_identity(
    marker: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert marker in source
    source = source.replace(marker, "", 1)

    errors = _validate_ci_workflow(source, tmp_path, monkeypatch)

    assert (
        "CI run-name must preserve PR evidence and identify push event, branch, and SHA"
        in errors
    )


def test_ci_contract_rejects_missing_aggregate_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    def remove_release_dependency(workflow: dict[str, Any]) -> None:
        workflow["jobs"]["quality_aggregate"]["needs"].remove("release_validation")

    source = _mutate_ci_workflow(source, remove_release_dependency)

    errors = _validate_ci_workflow(source, tmp_path, monkeypatch)

    assert "CI aggregate must require every ordinary validation job" in errors


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (
            lambda step: step.__setitem__(
                "run", step["run"].replace("--cov-branch", "", 1)
            ),
            "CI config-flow step must retain branch coverage enforcement",
        ),
        (
            lambda step: step.__setitem__(
                "run", step["run"].replace("--cov-fail-under=100", "", 1)
            ),
            "CI config-flow step must retain 100% line and branch coverage",
        ),
        (
            lambda step: step.__setitem__(
                "run",
                step["run"].replace(
                    "--cov=custom_components.allpowers_ble._config_flow.discovery",
                    "",
                    1,
                ),
            ),
            "CI config-flow step must run the complete config-flow test suite",
        ),
        (
            lambda step: step.__setitem__("if", "github.event_name == 'pull_request'"),
            "CI config-flow step must run for pushes and pull requests",
        ),
        (
            lambda step: step.__setitem__("continue-on-error", "true"),
            "CI config-flow step must not ignore test failures",
        ),
    ],
)
def test_ci_contract_rejects_weakened_or_skipped_config_flow_step(
    mutation: Callable[[dict[str, Any]], None],
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    def mutate_step(workflow: dict[str, Any]) -> None:
        mutation(_config_flow_step(workflow))

    source = _mutate_ci_workflow(source, mutate_step)

    errors = _validate_ci_workflow(source, tmp_path, monkeypatch)

    assert expected in errors


def test_ci_contract_rejects_skipped_short_validation_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    def restrict_job(workflow: dict[str, Any]) -> None:
        workflow["jobs"]["short_validation"]["if"] = (
            "github.event_name == 'pull_request'"
        )

    source = _mutate_ci_workflow(source, restrict_job)

    errors = _validate_ci_workflow(source, tmp_path, monkeypatch)

    assert "CI short_validation job must run for pushes and pull requests" in errors
