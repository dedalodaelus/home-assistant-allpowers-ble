"""Scope matrix-validation behavior."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from scripts.hil import qualification_validation as validator

from tests.hil.support.qualification_validation_fixtures import (
    _matrix,
    _qualified_run,
)


def test_feature_scope_ignores_other_controls_and_unselected_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(
        tmp_path,
        "active_proxy",
        "ac-only",
        now,
        not_applicable_capability="light_output",
    )
    run["qualification_status"] = "inconclusive"
    for feature in validator.REQUIRED_WRITE_CAPABILITIES:
        if feature in {"ac_output", "light_output"}:
            continue
        run["write_capabilities"][feature] = {
            "status": "inconclusive",
            "evidence": [],
        }
        run["feature_presence"][feature] = {"status": "unknown", "evidence": []}
    matrix = _matrix([run])
    matrix["revisions"].append(
        {
            "id": "volix-p1800-hw03",
            "model": "VOLIX P1800",
            "hardware_version": "0.3",
            "raw_hardware_version": "0x03",
            "privacy_review": "pass",
            "runs": [],
            "legacy_results": [],
        }
    )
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

    assert errors == []


def test_reviewed_physical_absence_can_be_not_applicable_without_gatt_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(
        tmp_path,
        "active_proxy",
        "absent-light",
        now,
        not_applicable_capability="light_output",
    )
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
        feature_scope="light_output",
    )

    assert errors == []


def test_not_applicable_rejects_unknown_or_unreviewed_presence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)

    def errors_for(run: dict[str, Any]) -> list[str]:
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
            feature_scope="light_output",
        )
        return errors

    unknown = _qualified_run(
        tmp_path,
        "active_proxy",
        "unknown-light",
        now,
        not_applicable_capability="light_output",
    )
    unknown["feature_presence"]["light_output"]["status"] = "unknown"
    assert any("cannot be not_applicable" in error for error in errors_for(unknown))

    unreviewed = _qualified_run(
        tmp_path,
        "active_proxy",
        "unreviewed-light",
        now,
        not_applicable_capability="light_output",
    )
    unreviewed["feature_presence"]["light_output"].pop("reviewed_by")
    assert any(
        "requires reviewed evidence and reviewer" in error
        for error in errors_for(unreviewed)
    )

    no_evidence = _qualified_run(
        tmp_path,
        "active_proxy",
        "no-absence-evidence",
        now,
        not_applicable_capability="light_output",
    )
    no_evidence["feature_presence"]["light_output"]["evidence"] = []
    assert any(
        "evidence must be a non-empty list" in error
        for error in errors_for(no_evidence)
    )


def test_feature_scope_rejects_unverified_provenance_and_crossed_capture_bindings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)

    def errors_for(run: dict[str, Any]) -> list[str]:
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
        return errors

    experimental = _qualified_run(tmp_path, "active_proxy", "experimental", now)
    experimental["authorization_context"] = "experimental_hil"
    experimental["authorization_context_source"] = "experimental_hil_grant"
    assert any(
        "experimental_hil run cannot claim production qualification pass" in error
        for error in errors_for(experimental)
    )

    missing_provenance = _qualified_run(
        tmp_path, "active_proxy", "missing-provenance", now
    )
    missing_provenance.pop("authorization_context_source")
    assert any(
        "authorization_context_source" in error
        for error in errors_for(missing_provenance)
    )

    crossed_session = _qualified_run(tmp_path, "active_proxy", "cross-session", now)
    crossed_session["session_id"] = "different-session"
    assert any(
        "route- and operation-bound capture row" in error
        for error in errors_for(crossed_session)
    )

    crossed_build = _qualified_run(tmp_path, "active_proxy", "cross-build", now)
    crossed_build["build_fingerprint"] = "c" * 64
    crossed_build["installed_fingerprint"] = "c" * 64
    crossed_build["checkout_fingerprint"] = "c" * 64
    assert any(
        "route- and operation-bound capture row" in error
        for error in errors_for(crossed_build)
    )

    unreviewed = _qualified_run(tmp_path, "active_proxy", "unreviewed-pass", now)
    unreviewed["write_capabilities"]["ac_output"].pop("physical_review")
    assert any(
        "requires a physical_review record with assurance" in error
        for error in errors_for(unreviewed)
    )
