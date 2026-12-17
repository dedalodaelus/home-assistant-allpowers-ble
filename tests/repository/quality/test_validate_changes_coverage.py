"""Local coverage metadata integration with the change-aware runner."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.repository.quality import validate_changes as changes


@pytest.mark.parametrize(("metadata_status", "expected"), [(0, 0), (1, 1)])
def test_runner_records_unit_shard_metadata_and_propagates_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    metadata_status: int,
    expected: int,
) -> None:
    commands: list[tuple[str, ...]] = []
    metadata_calls: list[tuple[str | None, Path]] = []
    monkeypatch.setattr(changes, "ROOT", tmp_path)

    def run(command: Sequence[str], **_: object) -> SimpleNamespace:
        commands.append(tuple(command))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(
        changes.subprocess,
        "run",
        run,
    )

    def record(coverage_file: str | None, *, root: Path) -> int:
        metadata_calls.append((coverage_file, root))
        return metadata_status

    monkeypatch.setattr(changes, "record_unit_coverage_metadata", record)
    check = changes.CHECKS["unit-review"]

    assert changes._run_check(check) == expected
    assert commands == [check.command]
    assert metadata_calls == [(".coverage.hil-review", tmp_path)]
