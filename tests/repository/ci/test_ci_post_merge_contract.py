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


def _quality_step(workflow: dict[str, Any], step_id: str) -> dict[str, Any]:
    steps = workflow["jobs"]["quality"]["steps"]
    return next(step for step in steps if step.get("id") == step_id)


def _real_ha_job() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    workflow = yaml.load(
        Path(".github/workflows/ci.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    job = workflow["jobs"]["real_ha_tests"]
    return job, job["steps"]


def test_ci_contract_preserves_post_merge_jobs_and_pr_evidence() -> None:
    errors: list[str] = []

    validate_workflow_contracts._validate_ci_post_merge_contract(errors)

    assert errors == []


def test_ci_quality_contract_accepts_parsed_workflow_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    dumped = _mutate_ci_workflow(source, lambda workflow: None)

    errors = _validate_ci_workflow(dumped, tmp_path, monkeypatch)

    assert errors == []


@pytest.mark.parametrize(
    ("step_id", "mutation", "expected"),
    [
        (step_id, "remove", f"CI quality step '{step_id}' must appear exactly once")
        for step_id in (
            "structural_audit",
            "upload_structural_audit_reports",
            "pre_commit",
            "mypy",
            "pylint",
        )
    ]
    + [
        (step_id, "duplicate", f"CI quality step '{step_id}' must appear exactly once")
        for step_id in (
            "structural_audit",
            "upload_structural_audit_reports",
            "pre_commit",
            "mypy",
            "pylint",
        )
    ]
    + [
        (
            step_id,
            "if",
            f"CI quality step '{step_id}' has an invalid if"
            if step_id
            in {"structural_audit", "upload_structural_audit_reports", "pylint"}
            else f"CI quality step '{step_id}' has an invalid if condition",
        )
        for step_id in (
            "structural_audit",
            "upload_structural_audit_reports",
            "pre_commit",
            "mypy",
            "pylint",
        )
    ]
    + [
        (
            step_id,
            "continue-expression",
            f"CI quality step '{step_id}' must not tolerate errors",
        )
        for step_id in (
            "structural_audit",
            "upload_structural_audit_reports",
            "pre_commit",
            "mypy",
            "pylint",
        )
    ]
    + [
        (
            step_id,
            "continue-true",
            f"CI quality step '{step_id}' must not tolerate errors",
        )
        for step_id in (
            "structural_audit",
            "upload_structural_audit_reports",
            "pre_commit",
            "mypy",
            "pylint",
        )
    ]
    + [
        (step_id, "run", f"CI quality step '{step_id}' has an invalid run command")
        for step_id in ("structural_audit", "pre_commit", "mypy", "pylint")
    ]
    + [
        (
            "structural_audit",
            "env.AUDIT_SHA",
            "CI quality step 'structural_audit' has an invalid env.AUDIT_SHA",
        ),
        (
            "structural_audit",
            "env.BASELINE_SHA",
            "CI quality step 'structural_audit' has an invalid env.BASELINE_SHA",
        ),
        (
            "structural_audit",
            "if",
            "CI quality step 'structural_audit' has an invalid if",
        ),
        (
            "upload_structural_audit_reports",
            "if-no-files-found-missing",
            "CI quality step 'upload_structural_audit_reports' has an invalid with.if-no-files-found",
        ),
        (
            "upload_structural_audit_reports",
            "if-no-files-found-warn",
            "CI quality step 'upload_structural_audit_reports' has an invalid with.if-no-files-found",
        ),
        (
            "upload_structural_audit_reports",
            "if-no-files-found-ignore",
            "CI quality step 'upload_structural_audit_reports' has an invalid with.if-no-files-found",
        ),
        (
            "upload_structural_audit_reports",
            "with.path",
            "CI quality step 'upload_structural_audit_reports' has an invalid with.path",
        ),
        (
            "upload_structural_audit_reports",
            "with.name",
            "CI quality step 'upload_structural_audit_reports' has an invalid with.name",
        ),
    ],
)
def test_ci_quality_contract_rejects_weakened_steps(
    step_id: str,
    mutation: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    def apply(workflow: dict[str, Any]) -> None:
        steps = workflow["jobs"]["quality"]["steps"]
        step = _quality_step(workflow, step_id)
        if mutation == "remove":
            steps.remove(step)
        elif mutation == "duplicate":
            steps.append(step.copy())
        elif mutation == "if":
            step["if"] = "false"
        elif mutation.startswith("continue"):
            step["continue-on-error"] = (
                "${{ failure() }}" if mutation.endswith("expression") else "true"
            )
        elif mutation == "run":
            step["run"] += " || true"
        elif mutation.startswith("env."):
            step["env"][mutation.partition(".")[2]] = (
                "${{ github.event.pull_request.head.sha }}"
                if mutation.endswith("AUDIT_SHA")
                else "${{ github.sha }}"
            )
        elif mutation == "if-no-files-found-missing":
            del step["with"]["if-no-files-found"]
        elif mutation.startswith("if-no-files-found-"):
            step["with"]["if-no-files-found"] = mutation.rpartition("-")[2]
        elif mutation.startswith("with."):
            step["with"][mutation.partition(".")[2]] = "wrong-value"

    errors = _validate_ci_workflow(
        _mutate_ci_workflow(source, apply), tmp_path, monkeypatch
    )

    assert expected in errors


@pytest.mark.parametrize(
    ("step_id", "kind", "expected"),
    [
        (
            "dependencies",
            kind,
            "CI quality step 'dependencies' must appear exactly once",
        )
        for kind in ("remove",)
    ]
    + [
        (
            "dependencies",
            "if",
            "CI quality step 'dependencies' has an invalid if condition",
        ),
        (
            "dependencies",
            "continue",
            "CI quality step 'dependencies' must not tolerate errors",
        ),
    ]
    + [
        ("sync_policy", kind, "CI quality step 'sync_policy' must appear exactly once")
        for kind in ("remove",)
    ]
    + [
        (
            "sync_policy",
            "if",
            "CI quality step 'sync_policy' has an invalid if condition",
        ),
        (
            "sync_policy",
            "continue",
            "CI quality step 'sync_policy' must not tolerate errors",
        ),
    ]
    + [
        (
            "pre_commit_clean",
            kind,
            "CI quality step 'pre_commit_clean' must appear exactly once",
        )
        for kind in ("remove",)
    ]
    + [
        (
            "pre_commit_clean",
            "if",
            "CI quality step 'pre_commit_clean' has an invalid if condition",
        ),
        (
            "pre_commit_clean",
            "continue",
            "CI quality step 'pre_commit_clean' must not tolerate errors",
        ),
    ]
    + [
        (
            "repository_policy",
            kind,
            "CI quality step 'repository_policy' must appear exactly once",
        )
        for kind in ("remove",)
    ]
    + [
        (
            "repository_policy",
            "if",
            "CI quality step 'repository_policy' has an invalid if condition",
        ),
        (
            "repository_policy",
            "continue",
            "CI quality step 'repository_policy' must not tolerate errors",
        ),
    ]
    + [
        (
            "ha_candidate_validation",
            kind,
            "CI quality step 'ha_candidate_validation' must appear exactly once",
        )
        for kind in ("remove",)
    ]
    + [
        (
            "ha_candidate_validation",
            "if",
            "CI quality step 'ha_candidate_validation' has an invalid if condition",
        ),
        (
            "ha_candidate_validation",
            "continue",
            "CI quality step 'ha_candidate_validation' must not tolerate errors",
        ),
    ],
)
def test_ci_quality_contract_requires_pylint_prerequisites(
    step_id: str,
    kind: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    def apply(workflow: dict[str, Any]) -> None:
        steps = workflow["jobs"]["quality"]["steps"]
        step = _quality_step(workflow, step_id)
        if kind == "remove":
            steps.remove(step)
        elif kind == "if":
            step["if"] = "false"
        else:
            step["continue-on-error"] = "true"

    errors = _validate_ci_workflow(
        _mutate_ci_workflow(source, apply), tmp_path, monkeypatch
    )

    assert expected in errors


@pytest.mark.parametrize(
    ("target", "kind", "expected"),
    [
        ("quality", "continue", "CI quality job must not tolerate errors"),
        ("quality", "if", "CI quality job must not have an if condition"),
        (
            "gate",
            "continue",
            "CI quality_aggregate step 'gate' must not tolerate errors",
        ),
        ("gate", "if", "CI quality_aggregate step 'gate' has an invalid if condition"),
        (
            "checkout-ref",
            "checkout",
            "CI quality checkout step must not override ref or repository",
        ),
        (
            "checkout-repository",
            "checkout",
            "CI quality checkout step must not override ref or repository",
        ),
        (
            "checkout-duplicate",
            "checkout",
            "CI quality job must have exactly one actions/checkout step",
        ),
    ],
)
def test_ci_quality_contract_propagates_job_and_gate_failures(
    target: str,
    kind: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    def apply(workflow: dict[str, Any]) -> None:
        if target == "quality":
            workflow["jobs"]["quality"][
                "continue-on-error" if kind == "continue" else "if"
            ] = "true"
        elif target == "gate":
            _quality_step(workflow, "unused")
        else:
            job = workflow["jobs"]["quality"]
            checkout = next(
                step for step in job["steps"] if step.get("id") == "checkout"
            )
            if target == "checkout-duplicate":
                job["steps"].append(checkout.copy())
            else:
                checkout.setdefault("with", {})[
                    "ref" if target.endswith("ref") else "repository"
                ] = "other"

    if target == "gate":

        def mutate_gate(workflow: dict[str, Any]) -> None:
            gate = next(
                step
                for step in workflow["jobs"]["quality_aggregate"]["steps"]
                if step.get("id") == "gate"
            )
            gate["continue-on-error" if kind == "continue" else "if"] = "true"

        apply_mutation = mutate_gate
    else:
        apply_mutation = apply

    errors = _validate_ci_workflow(
        _mutate_ci_workflow(source, apply_mutation), tmp_path, monkeypatch
    )

    assert expected in errors


@pytest.mark.parametrize("location", ["quality", "other_job"])
@pytest.mark.parametrize("mode", ["disabled", "warn", "without-always"])
def test_ci_quality_contract_ignores_matching_unrelated_upload_text(
    location: str,
    mode: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    def apply(workflow: dict[str, Any]) -> None:
        upload = _quality_step(workflow, "upload_structural_audit_reports")
        if mode == "disabled":
            upload["if"] = "false"
        elif mode == "warn":
            upload["with"]["if-no-files-found"] = "warn"
        else:
            upload["if"] = (
                "github.event_name == 'pull_request' && github.event.pull_request.base.ref == 'main'"
            )
        decoy = upload.copy()
        decoy["id"] = "unrelated_matching_upload"
        decoy["if"] = "always()"
        decoy["with"] = dict(upload["with"], **{"if-no-files-found": "error"})
        if location == "quality":
            workflow["jobs"]["quality"]["steps"].append(decoy)
        else:
            workflow["jobs"]["short_validation"]["steps"].append(decoy)

    errors = _validate_ci_workflow(
        _mutate_ci_workflow(source, apply), tmp_path, monkeypatch
    )

    expected = (
        "CI quality step 'upload_structural_audit_reports' has an invalid with.if-no-files-found"
        if mode == "warn"
        else "CI quality step 'upload_structural_audit_reports' has an invalid if"
    )
    assert expected in errors


def test_ci_quality_contract_allows_explicit_false_continue_on_error_and_action_pin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    def apply(workflow: dict[str, Any]) -> None:
        _quality_step(workflow, "mypy")["continue-on-error"] = "false"
        _quality_step(workflow, "upload_structural_audit_reports")["uses"] = (
            f"actions/upload-artifact@{'1' * 40}"
        )

    errors = _validate_ci_workflow(
        _mutate_ci_workflow(source, apply), tmp_path, monkeypatch
    )

    assert errors == []


def test_real_ha_matrix_selects_tested_and_hacs_minimum_stacks() -> None:
    job, steps = _real_ha_job()
    selection = next(step for step in steps if step.get("id") == "select_stack")
    install = next(step for step in steps if step.get("id") == "dependencies")
    summary = next(
        step
        for step in steps
        if step.get("name") == "Summarize real Home Assistant job phases"
    )
    run = selection["run"]

    assert job["name"] == "Real Home Assistant lifecycle harness (${{ matrix.shard }})"
    assert job["strategy"]["fail-fast"] == "false"
    assert job["strategy"]["matrix"]["shard"] == ["selected", "minimum"]
    assert "if" not in selection
    assert steps.index(selection) < steps.index(install)
    assert selection["env"]["CI_SHARD"] == "${{ matrix.shard }}"
    selected_branch, minimum_branch = run.split('elif [ "$CI_SHARD" = minimum ]', 1)
    assert 'if [ "$CI_SHARD" = selected ]' in run
    assert "sed -nE 's/^homeassistant==" in selected_branch
    assert '"${#versions[@]}" -ne 1' in selected_branch
    assert 'elif [ "$CI_SHARD" = minimum ]' in run
    assert "minimum_ha_version()" in run
    assert "uv pip install" not in selected_branch
    assert "scripts/sync_ha_test_deps.py" not in selected_branch
    assert '"homeassistant==$version"' in minimum_branch
    assert '"pytest-homeassistant[bluetooth]==$version"' in minimum_branch
    assert (
        'scripts/sync_ha_test_deps.py --sync --ha-version "$version"' in minimum_branch
    )
    assert "2026.11.3" not in run
    assert summary["env"]["CI_SHARD"] == "${{ matrix.shard }}"
    assert (
        summary["env"]["CI_PHASE_SELECT_STACK"] == "${{ steps.select_stack.outcome }}"
    )
    assert all("continue-on-error" not in step for step in steps)
    assert all("|| true" not in step.get("run", "") for step in steps)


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
