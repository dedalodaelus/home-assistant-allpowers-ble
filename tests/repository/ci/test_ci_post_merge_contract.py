"""Protect CI's post-merge devel validation and PR evidence contracts."""

from __future__ import annotations

from pathlib import Path

import pytest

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


def test_ci_contract_preserves_post_merge_jobs_and_pr_evidence() -> None:
    errors: list[str] = []

    validate_workflow_contracts._validate_ci_post_merge_contract(errors)

    assert errors == []


def test_ci_contract_rejects_missing_devel_push_trigger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    source = source.replace("      - devel\n", "", 1)

    errors = _validate_ci_workflow(source, tmp_path, monkeypatch)

    assert "CI push trigger must include both main and devel branches" in errors


def test_ci_contract_rejects_removed_pull_request_trigger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    source = source.replace("  pull_request:\n", "  workflow_dispatch:\n", 1)

    errors = _validate_ci_workflow(source, tmp_path, monkeypatch)

    assert "CI workflow must retain its pull_request trigger" in errors
