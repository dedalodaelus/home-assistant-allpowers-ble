"""Protocol matrix-validation behavior."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from scripts.hil import qualification_validation as validator

from tests.hil.support.qualification_validation_fixtures import (
    _digest_manifest,
    _matrix,
    _qualified_run,
    _with_xor_checksum,
)


def test_protocol_capture_validation_checks_documented_frames() -> None:
    assert validator._valid_protocol_frame(
        "a56500b10101000372", "write", "rapid_consecutive_writes"
    )
    assert validator._valid_protocol_frame(
        "a565b10001080100640000000000001d", "notify", "golden_vector_replay"
    )
    assert validator._valid_protocol_frame(
        "a56500b1010202010170", "write", "eco_mode", requested_state=True
    )
    preserved_unknown_bit = _with_xor_checksum(
        bytes.fromhex("A5 65 00 B1 01 02 02 81 01")
    ).hex()
    assert validator._valid_protocol_frame(
        preserved_unknown_bit, "write", "eco_mode", requested_state=True
    )
    reserved_mode = _with_xor_checksum(
        bytes.fromhex("A5 65 00 B1 01 02 02 06 01")
    ).hex()
    assert not validator._valid_protocol_frame(
        reserved_mode, "write", "work_mode", requested_state=3
    )
    assert not validator._valid_protocol_frame(
        "AA550E00107A0102005A6BC1000000", "notify", "golden_vector_replay"
    )
    assert not validator._valid_protocol_frame(
        "a565b1000108010064000000000000", "notify", "golden_vector_replay"
    )  # declared length does not match
    assert not validator._valid_protocol_frame(
        "a565b100010801006400000000000001", "notify", "golden_vector_replay"
    )  # invalid checksum
    assert not validator._valid_protocol_frame(
        "a565b100010804006400000000000018", "notify", "golden_vector_replay"
    )  # unsupported command
    assert not validator._valid_protocol_frame(
        "a565b10001080100640000000000001d", "write", "golden_vector_replay"
    )  # notification cannot prove a write
    assert not validator._valid_protocol_frame(
        "a56500b10101000372", "write", "soak_24h"
    )  # unrelated operation
    assert not validator._valid_protocol_frame(
        "a56500b10101000372", "unexpected", "rapid_consecutive_writes"
    )  # unknown direction is not an outbound write


@pytest.mark.parametrize(
    "capability,mutation",
    [
        ("eco_mode", "frame_targets_other_field"),
        ("eco_timeout", "unsupported_timeout"),
        ("ac_output", "unsupported_transition"),
    ],
)
def test_strict_gate_rejects_capability_frame_false_positives(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capability: str,
    mutation: str,
) -> None:
    captured_at = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(tmp_path, "local_adapter", f"invalid-{mutation}", captured_at)
    capture_path = tmp_path / run["evidence"][0]
    rows = [json.loads(line) for line in capture_path.read_text().splitlines()]
    row = next(item for item in rows if item.get("capability") == capability)
    if mutation == "frame_targets_other_field":
        data = bytes.fromhex("A5 65 00 B1 01 02 02 02 01")
        row["frame_hex"] = _with_xor_checksum(data).hex()
    elif mutation == "unsupported_timeout":
        data = bytes.fromhex("A5 65 00 B1 01 02 02 00 03")
        row["frame_hex"] = _with_xor_checksum(data).hex()
    else:
        data = bytes.fromhex("A5 65 00 B1 01 01 00 01")
        row["frame_hex"] = _with_xor_checksum(data).hex()
    capture_path.write_text(
        "".join(json.dumps(item) + "\n" for item in rows), encoding="utf-8"
    )
    digest = _digest_manifest(tmp_path, run["evidence"])
    for result in [*run["scenarios"].values(), *run["write_capabilities"].values()]:
        result["physical_review"]["evidence_sha256"] = digest

    matrix_path = tmp_path / "matrix.json"
    matrix = _matrix([run])
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )

    assert any(capability in error and "capture row" in error for error in errors)


def test_strict_gate_rejects_undocumented_protocol_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_at = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(tmp_path, "local_adapter", "unsupported-model", captured_at)
    matrix = _matrix([run])
    revision = matrix["revisions"][0]
    revision.update({"id": "ap-r1500-hw03", "model": "AP R1500"})

    capture_path = tmp_path / run["evidence"][0]
    rows = [json.loads(line) for line in capture_path.read_text().splitlines()]
    for row in rows:
        row["revision_id"] = revision["id"]
    capture_path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    digest = _digest_manifest(tmp_path, run["evidence"])
    for result in [*run["scenarios"].values(), *run["write_capabilities"].values()]:
        result["physical_review"]["evidence_sha256"] = digest

    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    strict_errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )
    assert any("unsupported protocol profile" in error for error in strict_errors)

    non_strict_errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=30,
    )
    assert not any(
        "unsupported protocol profile" in error for error in non_strict_errors
    )


def test_strict_pass_rejects_scoped_reviewed_aa55_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_at = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(tmp_path, "local_adapter", "aa55-run", captured_at)
    capture_path = tmp_path / run["evidence"][0]
    rows = [json.loads(line) for line in capture_path.read_text().splitlines()]
    rows[0]["frame_hex"] = "AA550E00107A0102005A6BC1000000"
    capture_path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    digest = _digest_manifest(tmp_path, run["evidence"])
    for result in [*run["scenarios"].values(), *run["write_capabilities"].values()]:
        result["physical_review"]["evidence_sha256"] = digest

    matrix_path = tmp_path / "matrix.json"
    matrix = _matrix([run])
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    errors, _ = validator.validate_matrix(
        matrix,
        repo_root=tmp_path,
        matrix_path=matrix_path,
        require_pass=True,
        max_age_days=30,
    )

    assert any(
        "golden_vector_replay" in error and "capture row" in error for error in errors
    )


def test_strict_qualification_rejects_malformed_capture_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC) - timedelta(days=1)
    run = _qualified_run(tmp_path, "active_proxy", "truncated-capture", now)
    capture = tmp_path / run["evidence"][0]
    with capture.open("a", encoding="utf-8") as stream:
        stream.write('{"truncated":\n')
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

    assert any("route- and operation-bound capture row" in error for error in errors)
