"""Explicit repository-root isolation for qualification validation."""

from __future__ import annotations

from datetime import UTC, datetime
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.hil import cli
from scripts.hil._qualification.context import resolve_root
from scripts.validate_hil_qualification import validate_matrix
from scripts.hil.tiers import evaluate_tiers


def test_validation_and_evaluation_isolate_complete_bronze_evidence_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A root's valid Bronze proof cannot borrow same-path bytes from another root."""
    spec = importlib.util.spec_from_file_location(
        "qualification_root_bronze_fixture",
        Path(__file__).with_name("test_hil_tiers.py"),
    )
    assert spec is not None and spec.loader is not None
    fixture_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture_module)

    review_time = datetime(2026, 12, 3, 12, tzinfo=UTC)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return review_time if tz is not None else review_time.replace(tzinfo=None)

    monkeypatch.setattr(fixture_module, "datetime", FrozenDateTime)
    first_root, second_root = tmp_path / "first", tmp_path / "second"
    run_id = "same-relative-evidence-run"
    first = fixture_module._matrix_fixture(
        first_root,
        "bronze",
        run_id=run_id,
        captured_at=datetime(2026, 12, 1, 12, tzinfo=UTC),
    )
    second = fixture_module._matrix_fixture(
        second_root,
        "bronze",
        run_id=run_id,
        captured_at=datetime(2026, 12, 2, 12, tzinfo=UTC),
    )
    first_run = first["revisions"][0]["runs"][0]
    second_run = second["revisions"][0]["runs"][0]
    assert first_run["evidence"] == second_run["evidence"]
    evidence = first_run["evidence"][0]
    first_bytes = (first_root / evidence).read_bytes()
    second_bytes = (second_root / evidence).read_bytes()
    assert first_bytes != second_bytes

    first_matrix = first_root / "tests/hil/qualification_matrix.json"
    second_matrix = second_root / "tests/hil/qualification_matrix.json"
    first_matrix.write_text(json.dumps(first), encoding="utf-8")
    second_matrix.write_text(json.dumps(second), encoding="utf-8")

    def validate(payload: dict[str, Any], matrix_path: Path, root: Path) -> list[str]:
        return validate_matrix(
            payload,
            matrix_path=matrix_path,
            require_pass=False,
            max_age_days=None,
            repo_root=root,
        )[0]

    def tier(payload: dict[str, Any], root: Path) -> str:
        return evaluate_tiers(payload, repo_root=root)["tiers"][0]["tier"]

    assert validate(first, first_matrix, first_root) == []
    assert tier(first, first_root) == "bronze"

    selected_root = tmp_path / "selected"
    selected = {**first, "revisions": [{**first["revisions"][0], "runs": []}]}
    selected_matrix = selected_root / "tests/hil/qualification_matrix.json"
    selected_matrix.parent.mkdir(parents=True, exist_ok=True)
    selected_matrix.write_text(json.dumps(selected), encoding="utf-8")
    source_matrix = resolve_root() / "tests/hil/qualification_matrix.json"
    source_matrix_before = source_matrix.read_bytes()
    assert cli.main(["tiers"], repo_root=first_root) == 0
    assert json.loads(capsys.readouterr().out)["tiers"][0]["tier"] == "bronze"
    assert cli.main(["tiers"], repo_root=selected_root) == 0
    selected_output = json.loads(capsys.readouterr().out)["tiers"][0]
    assert selected_output["tier"] == "unqualified"
    assert source_matrix.read_bytes() == source_matrix_before
    assert validate(second, second_matrix, second_root) == []
    assert tier(second, second_root) == "bronze"

    # The matrix from root one has the same relative names but root two's
    # different bytes. Validation and evaluation must reject that cross-root use.
    cross_root_errors = validate(first, second_matrix, second_root)
    assert cross_root_errors
    assert tier(first, second_root) == "unqualified"

    for damage in ("tamper", "missing"):
        target = second_root / evidence
        if damage == "tamper":
            target.write_bytes(first_bytes)
        else:
            target.unlink()
        errors = validate(second, second_matrix, second_root)
        assert errors
        assert tier(second, second_root) == "unqualified"

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(second_bytes)
        assert validate(second, second_matrix, second_root) == []
        assert tier(second, second_root) == "bronze"

    assert validate(first, first_matrix, first_root) == []
    assert tier(first, first_root) == "bronze"
