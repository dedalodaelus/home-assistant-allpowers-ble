"""Synthetic capture and proof artifacts for HIL qualification fixtures."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scripts.hil import qualification_validation as validator
from scripts.hil.tiers import normalize_soak_evidence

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
    claims: dict[str, dict[str, Any]] = {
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
