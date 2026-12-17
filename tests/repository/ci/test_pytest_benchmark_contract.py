"""Tests for the isolated pytest benchmark workflow contract."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from packaging.requirements import InvalidRequirement, Requirement
import scripts.repository.quality.validate_workflow_contracts as workflow_contracts


def test_pytest_benchmark_workflow_contract_accepts_opt_in_configuration() -> None:
    errors: list[str] = []

    workflow_contracts._validate_pytest_benchmark_contract(errors)

    assert errors == []


def test_pytest_benchmark_workflow_contract_rejects_general_pull_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relative = Path(".github/workflows/pytest-benchmark.yml")
    source = Path(__file__).parents[3] / relative
    content = source.read_text(encoding="utf-8").replace("  push:", "  pull_request:")
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    target.write_text(content, encoding="utf-8")
    monkeypatch.setattr(workflow_contracts, "ROOT", tmp_path)
    errors: list[str] = []

    workflow_contracts._validate_pytest_benchmark_contract(errors)

    assert any("must not contain 'pull_request:'" in error for error in errors)


def test_changed_xdist_declaration_is_authoritative_and_override_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).parents[3]
    workflow = (root / ".github/workflows/pytest-benchmark.yml").read_text(
        encoding="utf-8"
    )
    requirements = (root / "requirements_test.txt").read_text(encoding="utf-8")
    requirements = requirements.replace("pytest-xdist==3.8.0", "pytest-xdist==3.9.0")
    (tmp_path / "requirements_test.txt").write_text(requirements, encoding="utf-8")
    target = tmp_path / ".github/workflows/pytest-benchmark.yml"
    target.parent.mkdir(parents=True)
    target.write_text(workflow, encoding="utf-8")
    monkeypatch.setattr(workflow_contracts, "ROOT", tmp_path)

    errors: list[str] = []
    workflow_contracts._validate_pytest_benchmark_contract(errors)
    assert errors == []

    injected = workflow.replace(
        "          python scripts/sync_ha_test_deps.py --check",
        "          uv pip install --python python pytest-xdist==3.8.0\n"
        "          python scripts/sync_ha_test_deps.py --check",
    )
    target.write_text(injected, encoding="utf-8")
    errors = []
    workflow_contracts._validate_pytest_benchmark_contract(errors)

    assert any("must not override pytest-xdist" in error for error in errors)


def test_benchmark_contract_requires_requirement_install_not_constraint_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).parents[3]
    relative = Path(".github/workflows/pytest-benchmark.yml")
    workflow = (root / relative).read_text(encoding="utf-8")
    workflow = workflow.replace("-r requirements_test.txt", "-c requirements_test.txt")
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    target.write_text(workflow, encoding="utf-8")
    (tmp_path / "requirements_test.txt").write_text(
        (root / "requirements_test.txt").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    monkeypatch.setattr(workflow_contracts, "ROOT", tmp_path)

    errors: list[str] = []
    workflow_contracts._validate_pytest_benchmark_contract(errors)

    assert any("must install requirements_test.txt" in error for error in errors)


def test_shared_coverage_requirement_is_included_and_root_managed() -> None:
    root = Path(__file__).parents[3]
    requirements = (root / "requirements_test.txt").read_text(encoding="utf-8")
    assert "-r requirements_coverage.txt" in requirements
    coverage_requirements = []
    for raw in (
        (root / "requirements_coverage.txt").read_text(encoding="utf-8").splitlines()
    ):
        try:
            requirement = Requirement(raw)
        except InvalidRequirement:
            continue
        if requirement.name.lower() == "coverage":
            coverage_requirements.append(requirement)
    assert len(coverage_requirements) == 1
    specifiers = tuple(coverage_requirements[0].specifier)
    assert len(specifiers) == 1 and specifiers[0].operator == "=="

    dependabot = yaml.safe_load(
        (root / ".github/dependabot.yml").read_text(encoding="utf-8")
    )
    root_pip_updates = [
        update
        for update in dependabot["updates"]
        if update["package-ecosystem"] == "pip" and update["directory"] == "/"
    ]
    assert len(root_pip_updates) == 1
    assert "coverage*" in root_pip_updates[0]["groups"]["test-tooling"]["patterns"]

    for relative in (
        ".github/workflows/ci.yml",
        ".github/workflows/pytest-benchmark.yml",
        ".github/workflows/quality-audit.yml",
    ):
        document = yaml.safe_load((root / relative).read_text(encoding="utf-8"))
        steps = [
            step
            for job in document["jobs"].values()
            for step in job.get("steps", [])
            if isinstance(step, dict)
            and str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
        ]
        assert steps
        assert all(
            "requirements_coverage.txt"
            in step.get("with", {}).get("cache-dependency-glob", "")
            for step in steps
        )

    ci = yaml.safe_load((root / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    unit_test_commands = [
        step["run"]
        for step in ci["jobs"]["unit_tests"]["steps"]
        if step.get("name") == "Unit and simulated transport tests"
    ]
    assert len(unit_test_commands) == 1
    assert "--cov-config=pyproject.toml" in unit_test_commands[0]
    metadata_commands = [
        line
        for line in unit_test_commands[0].splitlines()
        if "--coverage-config pyproject.toml" in line
    ]
    assert len(metadata_commands) == 1
