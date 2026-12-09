"""Bronze tier qualification behavior."""

from __future__ import annotations

import pytest
from pathlib import Path
import json
from tests.hil.support.qualification_fixtures import (
    _matrix_fixture,
    _output_result,
    _validate_and_evaluate,
)


@pytest.mark.parametrize(
    ("decoded_event", "expected_tier"),
    [("status_data_decoded", "bronze"), ("notification_decoded", "unqualified")],
)
def test_qualification_requires_status_typed_bronze_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decoded_event: str,
    expected_tier: str,
) -> None:
    matrix = _matrix_fixture(tmp_path, "bronze", bronze_decoded_event=decoded_event)
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert result["tiers"][0]["tier"] == expected_tier
    if expected_tier == "bronze":
        assert errors == []
    else:
        assert errors


@pytest.mark.parametrize("completion_event", [None, "write_error"])
def test_qualification_requires_successful_bronze_status_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    completion_event: str | None,
) -> None:
    matrix = _matrix_fixture(
        tmp_path,
        "bronze",
        bronze_write_completion_event=completion_event,
    )
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert errors
    assert result["tiers"][0]["tier"] == "unqualified"


def test_validator_and_evaluator_allow_bronze_while_write_gates_are_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "bronze")
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "bronze"
    assert set(result["tiers"][0]["evidence_links"]) == {
        path
        for proof in matrix["revisions"][0]["runs"][0]["bronze_evidence"].values()
        for path in proof["evidence"]
    }


def test_read_only_review_can_earn_bronze_but_never_write_tiers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "bronze")
    run = matrix["revisions"][0]["runs"][0]
    run["authorization_context"] = "read_only"
    run["authorization_context_source"] = "verified_read_only_session"
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "bronze"

    run["write_capabilities"]["ac_output"] = _output_result(
        run,
        matrix["revisions"][0],
        tmp_path,
        run["evidence"][0],
        "ac_output",
    )
    errors, _ = _validate_and_evaluate(tmp_path, matrix)
    assert any(
        "read_only authorization cannot contain write-capability" in e for e in errors
    )


def test_incomplete_provenance_stays_unqualified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "bronze")
    run = matrix["revisions"][0]["runs"][0]
    run["capture_completeness"] = "incomplete"
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "unqualified"


@pytest.mark.parametrize("mutation", ["missing", "tampered"])
def test_missing_or_tampered_bronze_evidence_cannot_earn_bronze(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    matrix = _matrix_fixture(tmp_path, "bronze")
    proof = matrix["revisions"][0]["runs"][0]["bronze_evidence"]["identity"]
    if mutation == "missing":
        missing = "tests/hil/fixtures/nonexistent-identity.json"
        proof["claim_artifact"] = missing
        proof["evidence"] = [missing]
    else:
        artifact_path = tmp_path / proof["claim_artifact"]
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        artifact["identity_confirmed"] = False
        artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert errors
    assert result["tiers"][0]["tier"] == "unqualified"
