"""Selection tier qualification behavior."""

from __future__ import annotations

import pytest
from pathlib import Path
from datetime import UTC, datetime, timedelta
from scripts.hil.tiers import evaluate_tiers
from tests.hil.support.qualification_fixtures import (
    _matrix_fixture,
    _output_result,
    _reviewed,
    _validate_and_evaluate,
)


def test_later_reviewed_failure_supersedes_prior_feature_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    older = _matrix_fixture(
        tmp_path, "gold", run_id="older", captured_at=now - timedelta(seconds=2)
    )
    newer = _matrix_fixture(
        tmp_path,
        "bronze",
        run_id="newer",
        captured_at=now - timedelta(seconds=1),
    )
    older_run = older["revisions"][0]["runs"][0]
    newer_run = newer["revisions"][0]["runs"][0]
    # A failed result has its own reviewed, scope-bound capture and cannot inherit
    # the older PASS even though the two runs share model/firmware/route.
    capture = newer_run["evidence"][0]
    newer_run["write_capabilities"]["eco_mode"] = _reviewed(tmp_path, "fail", [capture])
    newer_run["write_capabilities"]["eco_mode"]["physical_review"]["outcome"] = (
        "confirmed_fail"
    )
    older["revisions"][0]["runs"] = [older_run, newer_run]
    result = evaluate_tiers(older, repo_root=tmp_path)["tiers"][0]
    assert "eco_mode" not in result["qualified_features"]


def test_experimental_hil_result_cannot_qualify_production_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "bronze")
    run = matrix["revisions"][0]["runs"][0]
    run["authorization_context"] = "experimental_hil"
    run["authorization_context_source"] = "experimental_hil_grant"
    run["qualification_status"] = "inconclusive"
    run["write_capabilities"]["ac_output"] = _output_result(
        run,
        matrix["revisions"][0],
        tmp_path,
        run["evidence"][0],
        "ac_output",
    )
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "bronze"
    assert "ac_output" not in result["tiers"][0]["qualified_features"]
