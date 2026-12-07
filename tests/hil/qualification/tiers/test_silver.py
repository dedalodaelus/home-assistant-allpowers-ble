"""Silver tier qualification behavior."""

from __future__ import annotations

import pytest
from pathlib import Path
import json
from tests.hil.support.qualification_fixtures import (
    _digest,
    _matrix_fixture,
    _output_result,
    _validate_and_evaluate,
)


def test_schema_valid_reviewed_outputs_and_absent_light_earn_silver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "silver")
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "silver"
    assert "light_output" in result["tiers"][0]["exclusions"]


@pytest.mark.parametrize("tier", ["silver", "gold"])
def test_tier_assurance_includes_operator_attested_absent_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    matrix = _matrix_fixture(tmp_path, tier)
    light_presence = matrix["revisions"][0]["runs"][0]["feature_presence"][
        "light_output"
    ]
    light_presence["reviewed_by"] = "HIL operator"
    light_presence["assurance"] = "operator_attested"

    errors, result = _validate_and_evaluate(tmp_path, matrix)

    assert errors == []
    assert result["tiers"][0]["tier"] == tier
    assert result["tiers"][0]["assurance"][tier] == "mixed"


def test_v3_capture_scope_does_not_require_model_or_hardware_revision_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "silver")
    run = matrix["revisions"][0]["runs"][0]
    capture = run["evidence"][0]
    path = tmp_path / capture
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        row.pop("model", None)
        row.pop("hardware_revision", None)
    path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))
    for section in ("bronze_evidence", "scenarios", "write_capabilities"):
        for item in run[section].values():
            if capture in item.get("evidence", []):
                item["physical_review"]["evidence_sha256"] = _digest(
                    tmp_path, item["evidence"]
                )
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "silver"


def test_off_only_capture_does_not_satisfy_output_transition_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _matrix_fixture(tmp_path, "silver")
    run = matrix["revisions"][0]["runs"][0]
    output = _output_result(
        run,
        matrix["revisions"][0],
        tmp_path,
        run["evidence"][0],
        "ac_output",
    )
    run["write_capabilities"]["ac_output"] = output
    capture_path = tmp_path / run["evidence"][0]
    rows = [
        json.loads(line)
        for line in capture_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    capture_path.write_text(
        "".join(
            json.dumps(row, sort_keys=True) + "\n"
            for row in rows
            if not (
                row.get("capability") == "ac_output"
                and row.get("requested_state") is True
            )
        ),
        encoding="utf-8",
    )
    for records in (
        run["bronze_evidence"],
        run["scenarios"],
        run["write_capabilities"],
    ):
        for record in records.values():
            review = record.get("physical_review")
            if isinstance(review, dict) and run["evidence"][0] in record.get(
                "evidence", []
            ):
                review["evidence_sha256"] = _digest(tmp_path, record["evidence"])
    errors, result = _validate_and_evaluate(tmp_path, matrix)
    assert any("on transition lacks bound observation" in error for error in errors)
    assert result["tiers"][0]["tier"] == "bronze"


@pytest.mark.parametrize("action_stage", ["transition", "restoration"])
def test_malformed_output_frame_on_claimed_row_cannot_borrow_other_valid_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action_stage: str
) -> None:
    matrix = _matrix_fixture(tmp_path, "silver")
    revision = matrix["revisions"][0]
    run = revision["runs"][0]
    capture = run["evidence"][0]
    path = tmp_path / capture
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        if (
            row.get("capability") == "ac_output"
            and row.get("action_stage") == action_stage
        ):
            row["frame_hex"] = "a56500b10101000200"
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
    assert any("transition lacks bound observation" in error for error in errors)
    assert result["tiers"][0]["tier"] == "bronze"
