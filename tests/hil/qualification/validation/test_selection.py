"""Selection matrix-validation behavior."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from scripts.hil import qualification_validation as validator

from tests.hil.support.qualification_validation_fixtures import (
    _matrix,
    _qualified_run,
)


def test_max_age_days_rejects_negative_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["validate_hil_qualification.py", "--max-age-days", "-1"],
    )
    with pytest.raises(SystemExit) as error:
        validator.parse_args()
    assert error.value.code == 2


@pytest.mark.parametrize("age_days", [29, 30, 31, 90])
def test_strict_age_is_non_expiring_unless_audit_requested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age_days: int
) -> None:
    captured_at = datetime.combine(
        datetime.now(UTC).date() - timedelta(days=age_days),
        datetime.min.time(),
        tzinfo=UTC,
    )
    run = _qualified_run(tmp_path, "local_adapter", f"age-{age_days}", captured_at)
    matrix = _matrix([run])
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=None,
    )
    assert errors == []

    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )
    assert any("evidence is stale" in item for item in errors) is (age_days > 30)


def test_cli_strict_age_is_opt_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(validator.qualification_context, "DEFAULT_ROOT", tmp_path)
    captured_at = datetime.combine(
        datetime.now(UTC).date() - timedelta(days=90),
        datetime.min.time(),
        tzinfo=UTC,
    )
    run = _qualified_run(tmp_path, "local_adapter", "cli-90-day", captured_at)
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(_matrix([run])), encoding="utf-8")

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "validate_hil_qualification.py",
            "--matrix",
            str(matrix_path),
            "--require-pass",
        ],
    )
    assert validator.main() == 0
    assert "validation passed" in capsys.readouterr().out

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "validate_hil_qualification.py",
            "--matrix",
            str(matrix_path),
            "--require-pass",
            "--max-age-days",
            "30",
        ],
    )
    assert validator.main() == 1
    assert "evidence is stale" in capsys.readouterr().err


def test_hil_workflow_uses_age_only_for_explicit_manual_audit() -> None:
    workflow = (
        Path(__file__).resolve().parents[4]
        / ".github"
        / "workflows"
        / "hil-qualification.yml"
    ).read_text(encoding="utf-8")
    assert 'default: ""' in workflow
    assert 'if [[ -n "$HIL_MAX_AGE_DAYS" ]]; then' in workflow
    assert 'ARGS+=(--max-age-days "$HIL_MAX_AGE_DAYS")' in workflow
    assert "ARGS+=(--require-pass --max-age-days 30)" not in workflow
    assert (
        'elif [[ "${{ vars.REQUIRE_HIL_STABLE_GATE }}" == "true" ]]; then\n'
        "            ARGS+=(--require-pass)\n" in workflow
    )


def test_require_pass_rejects_future_run_without_requiring_second_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    matrix_path = tmp_path / "matrix.json"
    run = _qualified_run(
        tmp_path,
        "local_adapter",
        "future-run",
        now.replace(year=2099),
    )
    matrix = _matrix([run])
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )
    assert any("captured_at is in the future" in item for item in errors)
    assert not any("missing strict route" in item for item in errors)

    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
    )
    assert any("captured_at is in the future" in item for item in errors)


def test_strict_gate_uses_latest_eligible_run_and_ignores_imported_inconclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    runs = [
        _qualified_run(
            tmp_path,
            "local_adapter",
            "old-fail",
            now - timedelta(days=3),
            qualification="fail",
        ),
        _qualified_run(
            tmp_path,
            "local_adapter",
            "local-pass",
            now - timedelta(days=2),
            not_applicable_capability="car_charger",
        ),
        _qualified_run(
            tmp_path,
            "active_proxy",
            "proxy-pass",
            now - timedelta(days=2),
        ),
        {
            **_qualified_run(
                tmp_path,
                "local_adapter",
                "synthetic-import",
                now,
            ),
            "qualification_status": "inconclusive",
            "capture_completeness": "unknown",
            "build_verification": "unverified",
            "scenarios": {
                key: {"status": "inconclusive", "evidence": []}
                for key in validator.REQUIRED_SCENARIOS
            },
            "write_capabilities": {
                key: {"status": "inconclusive", "evidence": []}
                for key in validator.REQUIRED_WRITE_CAPABILITIES
            },
        },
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
    )
    assert errors == []

    runs.append(
        _qualified_run(
            tmp_path,
            "local_adapter",
            "newer-fail",
            now - timedelta(days=1),
            qualification="fail",
        )
    )
    matrix = _matrix(runs)
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )
    assert any("current run newer-fail" in item for item in errors)
    assert any("must be pass in require-pass mode" in item for item in errors)


def test_one_verified_route_qualifies_without_the_other_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(tmp_path, "active_proxy", "proxy-only", now)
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
    )

    assert errors == []
