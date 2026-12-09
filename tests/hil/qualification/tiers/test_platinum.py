"""Platinum tier qualification behavior."""

from __future__ import annotations

import pytest
from pathlib import Path
from tests.hil.support.qualification_fixtures import (
    _digest,
    _matrix_fixture,
    _runner_soak_artifact,
    _validate_and_evaluate,
)


@pytest.mark.parametrize("mode", ["short", "resumed", "interrupted"])
def test_short_resumed_and_interrupted_soaks_cannot_earn_platinum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    matrix = _matrix_fixture(tmp_path, "platinum", soak_mode=mode)
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert any("24-hour soak artifact" in error for error in errors)
    assert result["tiers"][0]["tier"] == "gold"


def test_actual_complete_soak_artifact_can_earn_platinum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "platinum")
    revision = matrix["revisions"][0]
    run = revision["runs"][0]
    scenario = run["scenarios"]["soak_24h"]
    soak = _runner_soak_artifact(run, revision, tmp_path)
    scenario["evidence"].append(soak)
    scenario["physical_review"]["evidence_sha256"] = _digest(
        tmp_path, scenario["evidence"]
    )
    scenario["physical_review"]["soak_artifact"] = soak
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "platinum"
