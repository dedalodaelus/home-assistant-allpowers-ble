"""Schema-validated tier evaluation against reviewed HIL evidence artifacts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from scripts import validate_hil_qualification as validator
from scripts.hil.tiers import evaluate_tiers, normalize_soak_evidence

REVISION = {
    "id": "r600-hw03",
    "model": "ALLPOWERS R600",
    "hardware_version": "0.3",
    "raw_hardware_version": "0x03",
    "privacy_review": "pass",
    "legacy_results": [],
}
OUTPUTS = {"ac_output", "dc_output", "light_output"}


def _digest(root: Path, paths: list[str]) -> dict[str, str]:
    return {
        path: hashlib.sha256((root / path).read_bytes()).hexdigest()
        for path in sorted(paths)
    }


def _write_json(root: Path, name: str, data: dict[str, Any]) -> str:
    path = f"tests/hil/fixtures/{name}.json"
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    return path


def _scope(run: dict[str, Any], revision: dict[str, Any]) -> dict[str, Any]:
    return {
        "revision_id": revision["id"],
        "model": revision["model"],
        "hardware_revision": revision["hardware_version"],
        "firmware_version": run["firmware_version"],
        "route": run["route"],
        "run_id": run["run_id"],
        "session_id": run["session_id"],
        "build_fingerprint": run["build_fingerprint"],
        "captured_at": run["captured_at"],
    }


def _reviewed(
    root: Path,
    status: str,
    evidence: list[str],
    **review_fields: Any,
) -> dict[str, Any]:
    return {
        "status": status,
        "evidence": evidence,
        "physical_review": {
            "outcome": "confirmed_pass" if status == "pass" else "confirmed_fail",
            "reviewed_by": "independent-reviewer",
            "reviewed_at": datetime.now(UTC).isoformat(),
            "assurance": "independently_reviewed",
            "evidence_sha256": _digest(root, evidence),
            **review_fields,
        },
    }


def _frame(operation: str, requested_state: Any = None) -> str:
    if operation in {
        "golden_vector_replay",
        "soak_24h",
        "upgrade_reload",
        "vendor_app_contention",
    }:
        return "a565b10001080100640000000000001d"
    if operation in {"stale_timeout_recovery", "reconnect_failover"}:
        return validator.STATUS_REQUEST.hex()
    if operation in OUTPUTS:
        mask = {"ac_output": 0x02, "dc_output": 0x01, "light_output": 0x20}[operation]
        data = bytes(
            (0xA5, 0x65, 0x00, 0xB1, 0x01, 0x01, 0x00, mask if requested_state else 0)
        )
    elif operation in {"eco_mode", "work_mode", "eco_timeout", "car_charger"}:
        requested_state = requested_state if requested_state is not None else 0
        flags = {
            "eco_mode": int(bool(requested_state)),
            "work_mode": int(requested_state) << 1,
            "eco_timeout": 0,
            "car_charger": 0x10 if requested_state else 0,
        }[operation]
        timeout = int(requested_state) if operation == "eco_timeout" else 1
        data = bytes((0xA5, 0x65, 0x00, 0xB1, 0x01, 0x02, 0x02, flags, timeout))
    else:
        data = bytes((0xA5, 0x65, 0x00, 0xB1, 0x01, 0x01, 0x00, 0x03))
    checksum = 0
    for byte in data:
        checksum ^= byte
    return (data + bytes((checksum,))).hex()


def _capture(run: dict[str, Any], revision: dict[str, Any], root: Path) -> str:
    rows: list[dict[str, Any]] = []
    common = _scope(run, revision)
    for scenario in validator.REQUIRED_SCENARIOS:
        direction = (
            "write"
            if scenario
            in {
                "rapid_consecutive_writes",
                "stale_timeout_recovery",
                "reconnect_failover",
            }
            else "notify"
        )
        rows.append(
            {
                **common,
                "scenario": scenario,
                "operation_id": scenario,
                "direction": direction,
                "frame_hex": _frame(scenario),
                "verdict": "ok",
                "physical_outcome": "pass",
            }
        )
    for feature in validator.REQUIRED_WRITE_CAPABILITIES:
        if feature == "light_output":
            continue
        states = (
            (True, False)
            if feature in OUTPUTS
            else (False,)
            if feature == "car_charger"
            else (True,)
        )
        for requested in states:
            rows.append(
                {
                    **common,
                    "capability": feature,
                    "operation_id": feature,
                    "requested_state": requested
                    if feature in OUTPUTS | {"eco_mode", "car_charger"}
                    else (0 if feature == "work_mode" else 1),
                    "direction": "write",
                    "action_stage": "transition",
                    "frame_hex": _frame(feature, requested),
                    "verdict": "ok",
                    "physical_outcome": "pass",
                }
            )
            restored = {
                "eco_mode": True,
                "work_mode": 0,
                "eco_timeout": 1,
                "car_charger": False,
            }.get(feature, not requested if feature in OUTPUTS else None)
            if restored is not None:
                rows.append(
                    {
                        **common,
                        "capability": feature,
                        "operation_id": feature,
                        "requested_state": restored,
                        "direction": "write",
                        "action_stage": "restoration",
                        "frame_hex": _frame(feature, restored),
                        "verdict": "ok",
                        "physical_outcome": "pass",
                    }
                )
    path = f"tests/hil/fixtures/{run['run_id']}-capture.jsonl"
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows),
        encoding="utf-8",
    )
    return path


def _bronze_records(
    run: dict[str, Any],
    revision: dict[str, Any],
    root: Path,
    capture: str,
    *,
    decoded_event: str = "status_data_decoded",
    write_completion_event: str | None = "write_ok",
) -> dict[str, Any]:
    protocol_rows = [
        {
            **_scope(run, revision),
            "capture_id": f"bronze-{run['run_id']}",
            "session_generation": 1,
            "seq": 1,
            "scenario": "read_only_snapshot",
            "operation_id": "read_only_snapshot",
            "event": "write_attempt",
            "direction": "write",
            "frame_hex": validator.STATUS_REQUEST.hex(),
            "verdict": "ok",
            "physical_outcome": "pass",
        },
    ]
    if write_completion_event is not None:
        protocol_rows.append(
            {
                **_scope(run, revision),
                "capture_id": f"bronze-{run['run_id']}",
                "session_generation": 1,
                "seq": 2,
                "scenario": "read_only_snapshot",
                "operation_id": "read_only_snapshot",
                "event": write_completion_event,
                "direction": "write",
                "verdict": "ok",
                "physical_outcome": "pass",
            }
        )
    protocol_rows.append(
        {
            **_scope(run, revision),
            "capture_id": f"bronze-{run['run_id']}",
            "session_generation": 1,
            "seq": 3 if write_completion_event is not None else 2,
            "scenario": "read_only_snapshot",
            "operation_id": "read_only_snapshot",
            "event": decoded_event,
            "direction": "notify",
            "verdict": "ok",
            "physical_outcome": "pass",
        },
    )
    with (root / capture).open("a", encoding="utf-8") as stream:
        for row in protocol_rows:
            stream.write(json.dumps(row, sort_keys=True) + "\n")
    records = {}
    claims = {
        "identity": {"identity_confirmed": True},
        "protocol_probe": {},
        "fresh_telemetry": {
            "fresh": True,
            "plausible": True,
            "sample_age_seconds": 10,
        },
    }
    for claim, values in claims.items():
        artifact = _write_json(
            root,
            f"{run['run_id']}-{claim}",
            {
                "artifact_type": "bronze_evidence",
                "claim": claim,
                **_scope(run, revision),
                **values,
            },
        )
        evidence = [artifact]
        record = {"claim_artifact": artifact}
        if claim == "protocol_probe":
            evidence.append(capture)
            record["capture_evidence"] = capture
        proof = _reviewed(root, "pass", evidence)
        proof.update(record)
        records[claim] = proof
    return records


def _output_result(
    run: dict[str, Any],
    revision: dict[str, Any],
    root: Path,
    capture: str,
    feature: str,
    *,
    states: tuple[str, ...] = ("on", "off"),
) -> dict[str, Any]:
    evidence = [capture]
    transitions = []
    initial = {"on": "off", "off": "on"}
    for state in states:
        path = _write_json(
            root,
            f"{run['run_id']}-{feature}-{state}",
            {
                "artifact_type": "output_transition",
                **_scope(run, revision),
                "feature": feature,
                "requested_state": state,
                "observed_state": state,
                "initial_state": initial[state],
                "restored": True,
                "restored_state": initial[state],
            },
        )
        evidence.append(path)
        transitions.append(
            {
                "state": state,
                "evidence": path,
                "capture_evidence": capture,
                "restoration_capture": capture,
            }
        )
    return _reviewed(root, "pass", evidence, output_transitions=transitions)


def _setting_result(
    run: dict[str, Any],
    revision: dict[str, Any],
    root: Path,
    capture: str,
    feature: str,
) -> dict[str, Any]:
    path = _write_json(
        root,
        f"{run['run_id']}-{feature}-restore",
        {
            "artifact_type": "feature_restoration",
            **_scope(run, revision),
            "feature": feature,
            "restored": True,
            "pre_state": {
                "eco_mode": True,
                "work_mode": 0,
                "eco_timeout": 1,
                "car_charger": False,
            }[feature],
            "restored_state": {
                "eco_mode": True,
                "work_mode": 0,
                "eco_timeout": 1,
                "car_charger": False,
            }[feature],
        },
    )
    return _reviewed(
        root,
        "pass",
        [capture, path],
        restoration_evidence=path,
        restoration_capture=capture,
    )


def _soak_artifact(
    run: dict[str, Any],
    revision: dict[str, Any],
    root: Path,
    mode: str,
) -> str:
    captured = datetime.fromisoformat(run["captured_at"])
    duration = 86400 if mode != "short" else 1800
    started = captured - timedelta(seconds=duration)
    samples = []
    interval = 300
    count = duration // interval + 1
    for index in range(count):
        samples.append(
            {
                "event": "sample",
                "elapsed_seconds": index * interval,
                "status_fresh": True,
                "telemetry": {"battery": {"value": 50, "verified": True}},
            }
        )
    traces = [
        {
            "event": "trace_window",
            "utc": (started + timedelta(seconds=3600 * index)).isoformat(),
            "saved": True,
            "complete": True,
            "capture_id_present": True,
            "observed_route": run["route"],
        }
        for index in range(1, 25 if mode != "short" else 2)
    ]
    summary = {
        "event": "segment_summary",
        **_scope(run, revision),
        "route": run["route"],
        "segment_started_utc": started.isoformat(),
        "segment_ended_utc": captured.isoformat(),
        "measured_seconds": duration,
        "sample_count": len(samples),
        "minimum_samples": 289,
        "trace_count": len(traces),
        "minimum_traces": 24,
        "maximum_gap_seconds": 300,
        "allowed_gap_seconds": 600,
        "dropped_traces": 0,
        "clock_discontinuities": 0,
        "outcome": "pass",
        "resumed": mode == "resumed",
        "interrupted": mode == "interrupted",
        "uninterrupted": mode == "normal",
    }
    path = f"tests/hil/fixtures/{run['run_id']}-soak-evidence.jsonl"
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "".join(
            json.dumps(row, sort_keys=True) + "\n"
            for row in [summary, *samples, *traces]
        ),
        encoding="utf-8",
    )
    return path


def _runner_soak_artifact(
    run: dict[str, Any], revision: dict[str, Any], root: Path
) -> str:
    scope = _scope(run, revision)
    started = datetime.fromisoformat(run["captured_at"]) - timedelta(seconds=86400)
    samples = [
        {
            "event": "sample",
            "utc": (started + timedelta(seconds=300 * index)).isoformat(),
            "elapsed_seconds": 300 * index,
            "session_generation": 7,
            "status_fresh": True,
            "telemetry": {"battery": {"value": 50, "verified": True}},
        }
        for index in range(289)
    ]
    windows = [
        {
            "event": "trace_window",
            "utc": (started + timedelta(seconds=3600 * index)).isoformat(),
            "capture_id_present": True,
            "observed_route": run["route"],
            "complete": True,
            "saved": True,
        }
        for index in range(1, 25)
    ]
    checkpoint = {
        "schema_version": 2,
        "scenario_id": "soak_24h_observation",
        "qualification_status": "inconclusive",
        "steps": [
            {
                "step_id": "soak_segment",
                "segment": 1,
                "outcome": "pass",
                "segment_started_utc": started.isoformat(),
                "ended_utc": run["captured_at"],
                "measured_seconds": 86400,
                "sample_count": len(samples),
                "trace_count": len(windows),
                "maximum_gap_seconds": 300,
                "dropped_traces": 0,
                "clock_discontinuities": 0,
            }
        ],
    }
    saved_traces = [
        {
            "complete": True,
            "observed_route": run["route"],
            "capture_id": f"capture-{index}",
        }
        for index in range(len(windows))
    ]
    rows = normalize_soak_evidence(scope, checkpoint, samples, windows, saved_traces)
    path = f"tests/hil/fixtures/{run['run_id']}-normalized-runner-soak.jsonl"
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows),
        encoding="utf-8",
    )
    return path


def _matrix_fixture(
    root: Path,
    tier: str,
    *,
    soak_mode: str = "normal",
    run_id: str = "tier-run",
    captured_at: datetime | None = None,
    bronze_decoded_event: str = "status_data_decoded",
    bronze_write_completion_event: str | None = "write_ok",
) -> dict[str, Any]:
    revision = dict(REVISION)
    run_time = captured_at or datetime.now(UTC).replace(microsecond=0)
    stamp = run_time.isoformat()
    run: dict[str, Any] = {
        "run_id": run_id,
        "firmware_version": "1.0",
        "route": "active_proxy",
        "captured_at": stamp,
        "tool_version": "1.0",
        "integration_version": "1.0",
        "build_verification": "verified",
        "capture_completeness": "complete",
        "qualification_status": "pending" if tier == "bronze" else "pass",
        "session_id": f"session-{run_id}",
        "build_fingerprint": "b" * 64,
        "installed_fingerprint": "b" * 64,
        "checkout_fingerprint": "b" * 64,
        "authorization_context": "production",
        "authorization_context_source": "reviewed_production_session",
    }
    capture = _capture(run, revision, root)
    run["evidence"] = [capture]
    run["bronze_evidence"] = _bronze_records(
        run,
        revision,
        root,
        capture,
        decoded_event=bronze_decoded_event,
        write_completion_event=bronze_write_completion_event,
    )
    absent = "tests/hil/fixtures/light-absence.md"
    (root / absent).parent.mkdir(parents=True, exist_ok=True)
    (root / absent).write_text(
        "Reviewed physical absence of light.\n", encoding="utf-8"
    )
    run["feature_presence"] = {
        feature: (
            {
                "status": "absent",
                "reviewed_by": "independent-reviewer",
                "reviewed_at": stamp,
                "assurance": "independently_reviewed",
                "evidence": [absent],
                "evidence_sha256": _digest(root, [absent]),
            }
            if feature == "light_output"
            else {
                "status": "present",
                "reviewed_by": "independent-reviewer",
                "reviewed_at": stamp,
                "assurance": "independently_reviewed",
                "evidence": [capture],
                "evidence_sha256": _digest(root, [capture]),
            }
        )
        for feature in validator.REQUIRED_WRITE_CAPABILITIES
    }
    scenarios = {
        key: {"status": "pending", "evidence": []}
        for key in validator.REQUIRED_SCENARIOS
    }
    capabilities = {
        key: {"status": "pending", "evidence": []}
        for key in validator.REQUIRED_WRITE_CAPABILITIES
    }
    if tier in {"silver", "gold", "platinum"}:
        scenarios["reconnect_failover"] = _reviewed(root, "pass", [capture])
        for feature in ("ac_output", "dc_output"):
            capabilities[feature] = _output_result(
                run, revision, root, capture, feature
            )
    if tier in {"gold", "platinum"}:
        for feature in validator.REQUIRED_WRITE_CAPABILITIES:
            if feature == "light_output":
                capabilities[feature] = {
                    "status": "not_applicable",
                    "rationale": "Reviewed physical absence.",
                    "evidence": [absent],
                }
            elif feature not in {"ac_output", "dc_output"}:
                capabilities[feature] = _setting_result(
                    run, revision, root, capture, feature
                )
    if tier == "platinum":
        soak = _soak_artifact(run, revision, root, soak_mode)
        scenarios["soak_24h"] = _reviewed(
            root, "pass", [capture, soak], soak_artifact=soak
        )
    run["scenarios"] = scenarios
    run["write_capabilities"] = capabilities
    revision["runs"] = [run]
    return {
        "schema_version": 3,
        "generated_at": datetime.now(UTC).date().isoformat(),
        "revisions": [revision],
    }


def _validate_and_evaluate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    matrix: dict[str, Any],
    *,
    check_archive_provenance: bool = True,
) -> tuple[list[str], dict[str, Any]]:
    monkeypatch.setattr(validator.qualification_context, "DEFAULT_ROOT", tmp_path)
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    errors, _ = validator.validate_matrix(
        matrix,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
        check_archive_provenance=check_archive_provenance,
    )
    return errors, evaluate_tiers(matrix)


@pytest.mark.parametrize(
    ("decoded_event", "expected_tier"),
    [("status_data_decoded", "bronze"), ("notification_decoded", "unqualified")],
)
def test_qualification_requires_status_typed_bronze_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decoded_event: str,
    expected_tier: str,
):
    matrix = _matrix_fixture(tmp_path, "bronze", bronze_decoded_event=decoded_event)
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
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
):
    matrix = _matrix_fixture(
        tmp_path,
        "bronze",
        bronze_write_completion_event=completion_event,
    )
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert errors
    assert result["tiers"][0]["tier"] == "unqualified"


def test_validator_and_evaluator_allow_bronze_while_write_gates_are_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    matrix = _matrix_fixture(tmp_path, "bronze")
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "bronze"
    assert set(result["tiers"][0]["evidence_links"]) == {
        path
        for proof in matrix["revisions"][0]["runs"][0]["bronze_evidence"].values()
        for path in proof["evidence"]
    }


def test_read_only_review_can_earn_bronze_but_never_write_tiers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    matrix = _matrix_fixture(tmp_path, "bronze")
    run = matrix["revisions"][0]["runs"][0]
    run["authorization_context"] = "read_only"
    run["authorization_context_source"] = "verified_read_only_session"
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "bronze"

    run["write_capabilities"]["ac_output"] = _output_result(
        run,
        matrix["revisions"][0],
        tmp_path,
        run["evidence"][0],
        "ac_output",
    )
    errors, _ = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert any(
        "read_only authorization cannot contain write-capability" in e for e in errors
    )


def test_schema_valid_reviewed_outputs_and_absent_light_earn_silver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    matrix = _matrix_fixture(tmp_path, "silver")
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "silver"
    assert "light_output" in result["tiers"][0]["exclusions"]


@pytest.mark.parametrize("tier", ["silver", "gold"])
def test_tier_assurance_includes_operator_attested_absent_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
):
    matrix = _matrix_fixture(tmp_path, tier)
    light_presence = matrix["revisions"][0]["runs"][0]["feature_presence"][
        "light_output"
    ]
    light_presence["reviewed_by"] = "HIL operator"
    light_presence["assurance"] = "operator_attested"

    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)

    assert errors == []
    assert result["tiers"][0]["tier"] == tier
    assert result["tiers"][0]["assurance"][tier] == "mixed"


def test_v3_capture_scope_does_not_require_model_or_hardware_revision_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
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
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "silver"


def test_off_only_capture_does_not_satisfy_output_transition_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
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
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert any("on transition lacks bound observation" in error for error in errors)
    assert result["tiers"][0]["tier"] == "bronze"


@pytest.mark.parametrize("action_stage", ["transition", "restoration"])
def test_malformed_output_frame_on_claimed_row_cannot_borrow_other_valid_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action_stage: str
):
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
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert any("transition lacks bound observation" in error for error in errors)
    assert result["tiers"][0]["tier"] == "bronze"


def test_gold_requires_reviewed_feature_restoration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    matrix = _matrix_fixture(tmp_path, "gold")
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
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
):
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
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert any("safe-restoration evidence" in error for error in errors)
    assert result["tiers"][0]["tier"] == "silver"


def test_gold_rejects_restoration_without_bound_physical_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    matrix = _matrix_fixture(tmp_path, "gold")
    run = matrix["revisions"][0]["runs"][0]
    run["write_capabilities"]["eco_mode"]["physical_review"]["restoration_capture"] = (
        "tests/hil/fixtures/missing-restoration.jsonl"
    )
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert any("safe-restoration evidence" in error for error in errors)
    assert result["tiers"][0]["tier"] == "silver"


def _exclude_feature_contract(
    matrix: dict[str, Any],
    root: Path,
    feature: str,
    *,
    safe: bool = True,
    assurance: str = "independently_reviewed",
) -> None:
    revision = matrix["revisions"][0]
    run = revision["runs"][0]
    rationale = (
        "This optional control is documented as unavailable and safely disabled."
    )
    session = _write_json(
        root,
        f"{run['run_id']}-session",
        {
            "data": {
                "runtime_capabilities": {
                    "schema_version": 2,
                    "model": "R600",
                    "hardware_revision": revision["hardware_version"],
                    "firmware_revision": run["firmware_version"],
                    "verified": True,
                    "identity_conflicted": False,
                    "connected": True,
                    "settings_fresh": True,
                    "pending_transaction": False,
                    "session_generation": 1,
                    "capabilities": {"car_charger_enabled": False},
                    "features": {
                        "car_charger": {
                            "physical_presence": "unknown",
                            "runtime_ready": True,
                        }
                    },
                },
                "device": {
                    "model": {
                        "value": "R600",
                        "verified": True,
                        "source": "ha_device_registry",
                    },
                    "hardware_version": {
                        "value": revision["hardware_version"],
                        "verified": True,
                        "source": "ha_device_registry",
                    },
                    "firmware_version": {
                        "value": run["firmware_version"],
                        "verified": True,
                        "source": "ha_device_registry",
                    },
                },
                "controls": {
                    "car_charger": {
                        "available": False,
                        "availability_verified": True,
                    }
                },
                "test_plan": {
                    "device": {
                        "model": "R600",
                        "hardware_revision": revision["hardware_version"],
                        "firmware_revision": run["firmware_version"],
                    },
                    "steps": [
                        {
                            "id": "car_charger_reversal",
                            "action": "exclude",
                            "eligibility": "review_required",
                            "physical_presence": "unknown",
                            "safe_disable_proof": {
                                "runtime_option_enabled": False,
                                "normal_control_available": False,
                            },
                        }
                    ],
                },
            }
        },
    )
    run["evidence"].append(session)
    source_session_sha256 = _digest(root, [session])[session]
    execution = _write_json(
        root,
        f"{run['run_id']}-tier-execution",
        {
            "steps": [
                {
                    "step_id": "car_charger_reversal",
                    "outcome": "pending_review",
                    "reason": "optional control is safely disabled; pending explicit reviewed exclusion",
                    "safe_disable_proof": {
                        "runtime_option_enabled": False,
                        "normal_control_available": False,
                    },
                }
            ]
        },
    )
    run["evidence"].append(execution)
    source_execution_sha256 = _digest(root, [execution])[execution]
    manifest = _write_json(
        root,
        f"{run['run_id']}-manifest",
        {"run_id": "source-tier-run"},
    )
    run["evidence"].append(manifest)
    evidence = _write_json(
        root,
        f"contract-{feature}",
        {
            "artifact_type": "feature_contract",
            "revision_id": revision["id"],
            "model": revision["model"],
            "hardware_revision": revision["hardware_version"],
            "feature": feature,
            "safely_disabled": safe,
            "rationale": rationale,
            "runtime_option_enabled": False,
            "normal_control_available": False,
            "source_run_id": run["run_id"],
            "source_archive_sha256": None,
            "source_session": session,
            "source_session_sha256": source_session_sha256,
            "source_execution": execution,
            "source_execution_sha256": source_execution_sha256,
        },
    )
    contract = _reviewed(root, "pass", [evidence])
    contract["evidence"] = [evidence]
    contract["physical_review"]["evidence_sha256"] = _digest(root, contract["evidence"])
    contract["physical_review"]["assurance"] = assurance
    if assurance == "operator_attested":
        contract["physical_review"]["reviewed_by"] = "device operator"
    contract.update(
        status="excluded",
        safely_disabled=safe,
        rationale=rationale,
    )
    revision["feature_contract"] = {feature: contract}
    revision["runs"][0]["feature_presence"][feature] = {"status": "unknown"}
    revision["runs"][0]["write_capabilities"][feature] = {
        "status": "pending",
        "evidence": [],
    }


def test_gold_accepts_only_reviewed_revision_contract_exclusions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    matrix = _matrix_fixture(tmp_path, "gold")
    _exclude_feature_contract(matrix, tmp_path, "car_charger")
    errors, result = _validate_and_evaluate(
        monkeypatch, tmp_path, matrix, check_archive_provenance=False
    )
    assert errors == []
    assert result["tiers"][0]["tier"] == "gold"
    assert any("car_charger" in item for item in result["tiers"][0]["exclusions"])


def test_gold_assurance_includes_operator_attested_feature_contract_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    matrix = _matrix_fixture(tmp_path, "gold")
    _exclude_feature_contract(
        matrix, tmp_path, "car_charger", assurance="operator_attested"
    )
    errors, result = _validate_and_evaluate(
        monkeypatch, tmp_path, matrix, check_archive_provenance=False
    )
    assert errors == []
    tier = result["tiers"][0]
    assert tier["tier"] == "gold"
    assert tier["assurance"]["gold"] == "mixed"
    assert any("car_charger" in item for item in tier["exclusions"])


def test_gold_rejects_feature_contract_when_safe_disable_source_digest_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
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
        monkeypatch, tmp_path, matrix, check_archive_provenance=False
    )
    assert any("feature_contract" in error for error in errors)
    assert result["tiers"][0]["tier"] == "silver"


def test_legacy_reviewed_absence_is_loadable_only_for_explicit_tier_rereview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    matrix = _matrix_fixture(tmp_path, "gold")
    run = matrix["revisions"][0]["runs"][0]
    absence = run["feature_presence"]["light_output"]
    absence.pop("assurance")
    absence.pop("evidence_sha256")
    matrix_path = tmp_path / "matrix.json"
    monkeypatch.setattr(validator.qualification_context, "DEFAULT_ROOT", tmp_path)
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

    strict_errors, _ = validator.validate_matrix(
        matrix, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert any(
        "absent feature light_output requires reviewed evidence" in error
        for error in strict_errors
    )
    assert evaluate_tiers(matrix)["tiers"][0]["tier"] == "bronze"

    legacy_review_errors, _ = validator.validate_matrix(
        matrix,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
        allow_legacy_tier_review=True,
    )
    assert legacy_review_errors == []
    assert evaluate_tiers(matrix)["tiers"][0]["tier"] == "bronze"


def test_free_form_exclusion_boolean_cannot_omit_unknown_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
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
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "silver"


@pytest.mark.parametrize("mode", ["short", "resumed", "interrupted"])
def test_short_resumed_and_interrupted_soaks_cannot_earn_platinum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
):
    matrix = _matrix_fixture(tmp_path, "platinum", soak_mode=mode)
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert any("24-hour soak artifact" in error for error in errors)
    assert result["tiers"][0]["tier"] == "gold"


def test_actual_complete_soak_artifact_can_earn_platinum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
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
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "platinum"


def test_incomplete_provenance_stays_unqualified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    matrix = _matrix_fixture(tmp_path, "bronze")
    run = matrix["revisions"][0]["runs"][0]
    run["capture_completeness"] = "incomplete"
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "unqualified"


@pytest.mark.parametrize("mutation", ["missing", "tampered"])
def test_missing_or_tampered_bronze_evidence_cannot_earn_bronze(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
):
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
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert errors
    assert result["tiers"][0]["tier"] == "unqualified"


def test_later_reviewed_failure_supersedes_prior_feature_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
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
    monkeypatch.setattr(validator.qualification_context, "DEFAULT_ROOT", tmp_path)
    result = evaluate_tiers(older)["tiers"][0]
    assert "eco_mode" not in result["qualified_features"]


def test_experimental_hil_result_cannot_qualify_production_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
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
    errors, result = _validate_and_evaluate(monkeypatch, tmp_path, matrix)
    assert errors == []
    assert result["tiers"][0]["tier"] == "bronze"
    assert "ac_output" not in result["tiers"][0]["qualified_features"]
