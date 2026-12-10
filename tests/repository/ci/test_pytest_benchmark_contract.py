"""Tests for the isolated pytest benchmark workflow contract."""

from __future__ import annotations

from pathlib import Path

import pytest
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
