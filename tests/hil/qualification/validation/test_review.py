"""Review matrix-validation behavior."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from scripts.hil import qualification_validation as validator

from tests.hil.support.qualification_validation_fixtures import (
    _capture_fixture,
    _digest_manifest,
    _matrix,
    _qualified_run,
)


def test_default_validation_rejects_unreviewed_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(tmp_path, "active_proxy", "unreviewed-default", now)
    run["write_capabilities"]["ac_output"].pop("physical_review")
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(_matrix([run])), encoding="utf-8")

    errors, _ = validator.validate_matrix(
        _matrix([run]),
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=30,
    )

    assert any(
        "ac_output requires a physical_review record with assurance" in error
        for error in errors
    )


def test_default_validation_rejects_unreviewed_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(
        tmp_path, "active_proxy", "unreviewed-fail", now, qualification="inconclusive"
    )
    run["write_capabilities"]["ac_output"]["status"] = "fail"
    run["write_capabilities"]["ac_output"].pop("physical_review")
    matrix = _matrix([run])
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=30,
    )

    assert any(
        "ac_output requires a physical_review record with assurance" in error
        for error in errors
    )


def test_default_validation_rejects_reviewed_fail_without_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(
        tmp_path,
        "active_proxy",
        "empty-evidence-fail",
        now,
        qualification="inconclusive",
    )
    result = run["write_capabilities"]["ac_output"]
    result["status"] = "fail"
    result["evidence"] = []
    result["physical_review"] = {
        "outcome": "confirmed_fail",
        "reviewed_by": "independent-reviewer",
        "reviewed_at": now.isoformat(),
    }
    matrix = _matrix([run])
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=30,
    )

    assert any(
        "write capability ac_output evidence must be a non-empty list" in error
        for error in errors
    )
    assert any(
        "write capability ac_output physical_review must record valid assurance"
        in error
        for error in errors
    )


def test_default_validation_rejects_overall_pass_without_result_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(
        tmp_path,
        "active_proxy",
        "empty-overall-pass",
        now,
        qualification="inconclusive",
    )
    run["qualification_status"] = "pass"
    for result_map in (run["scenarios"], run["write_capabilities"]):
        for result in result_map.values():
            result["status"] = "inconclusive"
            result.pop("physical_review", None)
    matrix = _matrix([run])
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=30,
    )

    assert any(
        "qualification_status pass requires at least one reviewed" in error
        for error in errors
    )


def test_physical_review_binds_every_evidence_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(tmp_path, "active_proxy", "multi-evidence", now)
    result = run["write_capabilities"]["ac_output"]
    second_evidence = "tests/hil/fixtures/second-evidence.md"
    second_path = tmp_path / second_evidence
    second_path.write_text("reviewed physical observation\n", encoding="utf-8")
    result["evidence"].append(second_evidence)
    result["physical_review"]["evidence_sha256"] = _digest_manifest(
        tmp_path, result["evidence"]
    )
    second_path.write_text("changed after review\n", encoding="utf-8")
    matrix = _matrix([run])
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=30,
    )

    assert any(
        "physical_review must record valid assurance" in error for error in errors
    )


def test_scoped_route_mismatch_does_not_qualify_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(tmp_path, "local_adapter", "local-only", now)
    matrix = _matrix([run])
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
        route_scope="active_proxy",
        revision_scope="r600-hw03",
        firmware_scope="1.0",
        feature_scope="ac_output",
    )

    assert any("no reviewed ac_output outcome" in error for error in errors)


def test_later_reviewed_feature_failure_supersedes_older_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=2)
    runs = [
        _qualified_run(tmp_path, "active_proxy", "ac-pass", now),
        _qualified_run(
            tmp_path,
            "active_proxy",
            "ac-fail",
            now + timedelta(days=1),
            qualification="fail",
        ),
    ]
    matrix = _matrix(runs)
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
        route_scope="active_proxy",
        revision_scope="r600-hw03",
        firmware_scope="1.0",
        feature_scope="ac_output",
    )

    assert any("must be pass or justified not_applicable" in error for error in errors)


def test_strict_gate_requires_routes_for_every_reported_firmware(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    runs = [
        _qualified_run(
            tmp_path,
            route,
            f"{route}-fw-1.1",
            now,
            firmware_version="1.1",
        )
        for route in sorted(validator.REQUIRED_ROUTES)
    ]
    # A newer inconclusive import on an already qualified firmware must not
    # supersede its latest eligible route result.
    inconclusive_1_1 = _qualified_run(
        tmp_path,
        "local_adapter",
        "import-fw-1.1",
        now + timedelta(hours=1),
        firmware_version="1.1",
    )
    inconclusive_1_1.update(
        qualification_status="inconclusive",
        capture_completeness="unknown",
        build_verification="unverified",
        scenarios={
            key: {"status": "inconclusive", "evidence": []}
            for key in validator.REQUIRED_SCENARIOS
        },
        write_capabilities={
            key: {"status": "inconclusive", "evidence": []}
            for key in validator.REQUIRED_WRITE_CAPABILITIES
        },
    )
    runs.append(inconclusive_1_1)
    matrix_path = tmp_path / "matrix.json"

    def errors_for(current_runs: list[dict[str, Any]]) -> list[str]:
        matrix = _matrix(current_runs)
        matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
        errors, _ = validator.validate_matrix(
            matrix,
            repo_root=tmp_path,
            matrix_path=matrix_path,
            require_pass=True,
            max_age_days=30,
        )
        return errors

    assert errors_for(runs) == []

    inconclusive_1_2 = _qualified_run(
        tmp_path,
        "local_adapter",
        "import-fw-1.2",
        now + timedelta(hours=2),
        firmware_version="1.2",
    )
    inconclusive_1_2.update(
        qualification_status="inconclusive",
        capture_completeness="unknown",
        build_verification="unverified",
        scenarios={
            key: {"status": "inconclusive", "evidence": []}
            for key in validator.REQUIRED_SCENARIOS
        },
        write_capabilities={
            key: {"status": "inconclusive", "evidence": []}
            for key in validator.REQUIRED_WRITE_CAPABILITIES
        },
    )
    runs.append(inconclusive_1_2)
    errors = errors_for(runs)
    assert any("firmware 1.2 has no eligible observed route" in item for item in errors)

    runs.extend(
        _qualified_run(
            tmp_path,
            route,
            f"{route}-fw-1.2",
            now + timedelta(hours=3),
            firmware_version="1.2",
        )
        for route in sorted(validator.REQUIRED_ROUTES)
    )
    assert errors_for(runs) == []


def test_strict_gate_rejects_note_only_or_wrong_route_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    runs = [
        _qualified_run(tmp_path, route, f"{route}-run", now)
        for route in sorted(validator.REQUIRED_ROUTES)
    ]
    note = "tests/hil/fixtures/note.md"
    note_path = tmp_path / note
    note_path.write_text("All tests passed.\n", encoding="utf-8")
    runs[0]["scenarios"]["golden_vector_replay"]["evidence"] = [note]
    matrix = _matrix(runs)
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )
    assert any("route- and operation-bound capture row" in item for item in errors)


def test_capture_evidence_is_bound_to_revision_firmware_run_and_timestamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    runs = [
        _qualified_run(
            tmp_path,
            route,
            f"{route}-fw-{firmware}",
            now,
            firmware_version=firmware,
        )
        for firmware in ("1.1", "1.2")
        for route in sorted(validator.REQUIRED_ROUTES)
    ]
    matrix_path = tmp_path / "matrix.json"
    matrix = _matrix(runs)
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )
    assert errors == []

    source = next(run for run in runs if run["run_id"] == "local_adapter-fw-1.1")
    target = next(run for run in runs if run["run_id"] == "local_adapter-fw-1.2")
    target["scenarios"]["golden_vector_replay"]["evidence"] = source["evidence"]
    matrix = _matrix(runs)
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )
    assert any("route- and operation-bound capture row" in item for item in errors)

    target["scenarios"]["golden_vector_replay"]["evidence"] = [
        f"tests/hil/fixtures/{target['run_id']}.jsonl"
    ]
    target["captured_at"] = (now + timedelta(days=1)).isoformat()
    matrix = _matrix(runs)
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )
    assert any("route- and operation-bound capture row" in item for item in errors)

    target["captured_at"] = now.isoformat()
    matrix = _matrix(runs)
    matrix["revisions"][0]["id"] = "other-revision"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )
    assert any("route- and operation-bound capture row" in item for item in errors)

    wrong_route_name = (
        "local_adapter" if runs[0]["route"] == "active_proxy" else "active_proxy"
    )
    wrong_route = _capture_fixture(
        tmp_path,
        wrong_route_name,
        f"{runs[0]['run_id']}-route-mismatch",
        firmware_version=runs[0]["firmware_version"],
        captured_at=runs[0]["captured_at"],
        row_run_id=runs[0]["run_id"],
        verdict="ok",
    )
    runs[0]["scenarios"]["golden_vector_replay"]["evidence"] = [wrong_route]
    matrix = _matrix(runs)
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )
    assert any("route- and operation-bound capture row" in item for item in errors)
