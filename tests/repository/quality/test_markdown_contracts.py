"""Behavioral tests for machine-consumed Markdown contracts."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.repository.quality import validate_markdown_contracts as markdown


def test_readiness_contract_rejects_bad_status_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    quality = docs / "quality.md"
    content = (
        "## 1.0 readiness contract\n\n"
        "| Criterion | How it is measured | Evidence | Status | Blocking issues |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| IQS-1 | pytest | [run](evidence.md) | {status} | - |\n\n"
        "## Stable release review cadence\n"
    )
    quality.write_text(content.format(status="Unknown"), encoding="utf-8")
    monkeypatch.setattr(markdown, "ROOT", tmp_path)

    errors: list[str] = []
    markdown.validate_quality_readiness_contract(errors)
    assert errors == [
        "docs/quality.md readiness status must be one of ['Blocked', 'Done', 'N/A']; got 'Unknown' in 'IQS-1'"
    ]

    quality.write_text(content.format(status="Done"), encoding="utf-8")
    errors.clear()
    markdown.validate_quality_readiness_contract(errors)
    assert errors == []
