"""Gold tier qualification behavior."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from scripts.hil import qualification_validation as validator
from scripts.hil.tiers import evaluate_tiers

from tests.hil.support.qualification_fixtures import (
    _digest,
    _exclude_feature_contract,
    _matrix_fixture,
    _validate_and_evaluate,
)


def test_gold_requires_reviewed_feature_restoration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "gold")
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "gold"
    assert result["tiers"][0]["offline_regression_gate"] == (
        "run --suite transaction-safety --simulate"
    )
    assert (
        matrix["revisions"][0]["runs"][0]["scenarios"]["rapid_consecutive_writes"][
            "status"
        ]
        == "pending"
    )
    assert (
        matrix["revisions"][0]["runs"][0]["scenarios"]["stale_timeout_recovery"][
            "status"
        ]
        == "pending"
    )


def test_gold_rejects_malformed_restoration_row_even_with_other_valid_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "gold")
    run = matrix["revisions"][0]["runs"][0]
    capture = run["evidence"][0]
    path = tmp_path / capture
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        if (
            row.get("capability") == "eco_mode"
            and row.get("action_stage") == "restoration"
        ):
            row["frame_hex"] = "a56500b10102020100"
            break
    path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))
    for records in (
        run["bronze_evidence"],
        run["scenarios"],
        run["write_capabilities"],
    ):
        for item in records.values():
            if capture in item.get("evidence", []):
                item["physical_review"]["evidence_sha256"] = _digest(
                    tmp_path, item["evidence"]
                )
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert any("safe-restoration evidence" in error for error in errors)
    assert result["tiers"][0]["tier"] == "silver"


def test_gold_rejects_restoration_without_bound_physical_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "gold")
    run = matrix["revisions"][0]["runs"][0]
    run["write_capabilities"]["eco_mode"]["physical_review"]["restoration_capture"] = (
        "tests/hil/fixtures/missing-restoration.jsonl"
    )
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert any("safe-restoration evidence" in error for error in errors)
    assert result["tiers"][0]["tier"] == "silver"


def test_gold_accepts_only_reviewed_revision_contract_exclusions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "gold")
    _exclude_feature_contract(matrix, tmp_path, "car_charger")
    errors, result = _validate_and_evaluate(
        tmp_path, matrix, check_archive_provenance=False
    )
    assert errors == []
    assert result["tiers"][0]["tier"] == "gold"
    assert any("car_charger" in item for item in result["tiers"][0]["exclusions"])


def test_gold_assurance_includes_operator_attested_feature_contract_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "gold")
    _exclude_feature_contract(
        matrix, tmp_path, "car_charger", assurance="operator_attested"
    )
    errors, result = _validate_and_evaluate(
        tmp_path, matrix, check_archive_provenance=False
    )
    assert errors == []
    tier = result["tiers"][0]
    assert tier["tier"] == "gold"
    assert tier["assurance"]["gold"] == "mixed"
    assert any("car_charger" in item for item in tier["exclusions"])


def test_gold_rejects_feature_contract_when_safe_disable_source_digest_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "gold")
    _exclude_feature_contract(matrix, tmp_path, "car_charger")
    artifact_path = (
        tmp_path
        / matrix["revisions"][0]["feature_contract"]["car_charger"]["evidence"][0]
    )
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    source_path = tmp_path / artifact["source_session"]
    source = json.loads(source_path.read_text(encoding="utf-8"))
    source["data"]["controls"]["car_charger"]["available"] = True
    source_path.write_text(json.dumps(source), encoding="utf-8")

    errors, result = _validate_and_evaluate(
        tmp_path, matrix, check_archive_provenance=False
    )
    assert any("feature_contract" in error for error in errors)
    assert result["tiers"][0]["tier"] == "silver"


def test_legacy_reviewed_absence_is_loadable_only_for_explicit_tier_rereview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "gold")
    run = matrix["revisions"][0]["runs"][0]
    absence = run["feature_presence"]["light_output"]
    absence.pop("assurance")
    absence.pop("evidence_sha256")
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

    strict_errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
    )
    assert any(
        "absent feature light_output requires reviewed evidence" in error
        for error in strict_errors
    )
    assert evaluate_tiers(matrix, repo_root=tmp_path)["tiers"][0]["tier"] == "bronze"

    legacy_review_errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
        allow_legacy_tier_review=True,
    )
    assert legacy_review_errors == []
    assert evaluate_tiers(matrix, repo_root=tmp_path)["tiers"][0]["tier"] == "bronze"


def test_free_form_exclusion_boolean_cannot_omit_unknown_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "gold")
    run = matrix["revisions"][0]["runs"][0]
    run["feature_presence"]["car_charger"] = {"status": "unknown"}
    run["write_capabilities"]["car_charger"] = {"status": "pending", "evidence": []}
    run["contract_exclusions"] = {
        "car_charger": {
            "documented_unavailable": True,
            "safely_disabled": True,
            "rationale": "unchecked free-form assertion",
        }
    }
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "silver"
