"""Validation gates for firmware and route-scoped HIL matrix v2."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

from scripts.hil import qualification_validation as validator


def _digest_manifest(root: Path, evidence: list[str]) -> dict[str, str]:
    return {
        item: hashlib.sha256((root / item).read_bytes()).hexdigest()
        for item in sorted(evidence)
    }


def _result(
    evidence: str, tmp_path: Path, captured_at: datetime, *, status: str = "pass"
) -> dict[str, Any]:
    evidence_paths = [evidence]
    return {
        "status": status,
        "evidence": [evidence],
        "physical_review": {
            "outcome": "confirmed_pass" if status == "pass" else "confirmed_fail",
            "reviewed_by": "independent-reviewer",
            "reviewed_at": captured_at.isoformat(),
            "assurance": "independently_reviewed",
            "evidence_sha256": _digest_manifest(tmp_path, evidence_paths),
        },
    }


def _capture_fixture(
    tmp_path: Path,
    route: str,
    name: str,
    *,
    firmware_version: str,
    captured_at: str,
    row_run_id: str | None = None,
    session_id: str | None = None,
    build_fingerprint: str = "b" * 64,
    verdict: str = "ok",
    not_applicable_capability: str | None = None,
) -> str:
    relative = f"tests/hil/fixtures/{name}.jsonl"
    target = tmp_path / relative
    target.parent.mkdir(parents=True, exist_ok=True)

    def frame_for(operation: str, direction: str) -> str:
        if direction == "notify":
            data = bytes.fromhex("A5 65 B1 00 01 08 01 00 64 00 00 00 00 00 00 00")
        elif operation in {"stale_timeout_recovery", "reconnect_failover"}:
            return validator.STATUS_REQUEST.hex()
        elif operation in {"eco_mode", "work_mode", "eco_timeout", "car_charger"}:
            setting_flags = {
                "eco_mode": 0x01,
                "work_mode": 0x00,
                "eco_timeout": 0x00,
                "car_charger": 0x00,
            }[operation]
            data = bytes(
                (0xA5, 0x65, 0x00, 0xB1, 0x01, 0x02, 0x02, setting_flags, 0x01, 0x00)
            )
        elif operation in {"ac_output", "dc_output", "light_output"}:
            output_flag = {"ac_output": 0x02, "dc_output": 0x01, "light_output": 0x20}[
                operation
            ]
            data = bytes((0xA5, 0x65, 0x00, 0xB1, 0x01, 0x01, 0x00, output_flag, 0x00))
        else:
            data = bytes.fromhex("A5 65 00 B1 01 01 00 03 00")
        checksum = 0
        for byte in data[:-1]:
            checksum ^= byte
        return (data[:-1] + bytes((checksum,))).hex()

    rows: list[dict[str, Any]] = [
        {
            "route": route,
            "revision_id": "r600-hw03",
            "firmware_version": firmware_version,
            "run_id": row_run_id or name,
            "session_id": session_id or f"session-{row_run_id or name}",
            "build_fingerprint": build_fingerprint,
            "operation_id": scenario,
            "captured_at": captured_at,
            "scenario": scenario,
            "direction": "write"
            if scenario
            in {
                "rapid_consecutive_writes",
                "stale_timeout_recovery",
                "reconnect_failover",
            }
            else "notify",
            "frame_hex": frame_for(
                scenario,
                "write"
                if scenario
                in {
                    "rapid_consecutive_writes",
                    "stale_timeout_recovery",
                    "reconnect_failover",
                }
                else "notify",
            ),
            "verdict": verdict,
            "physical_outcome": "fail" if verdict == "fail" else "pass",
        }
        for scenario in validator.REQUIRED_SCENARIOS
    ]
    for capability in validator.REQUIRED_WRITE_CAPABILITIES:
        if capability == not_applicable_capability:
            continue
        is_na = capability == not_applicable_capability
        rows.append(
            {
                "route": route,
                "revision_id": "r600-hw03",
                "firmware_version": firmware_version,
                "run_id": row_run_id or name,
                "session_id": session_id or f"session-{row_run_id or name}",
                "build_fingerprint": build_fingerprint,
                "operation_id": capability,
                "captured_at": captured_at,
                "capability": capability,
                "requested_state": {
                    "ac_output": True,
                    "dc_output": True,
                    "light_output": True,
                    "eco_mode": True,
                    "work_mode": 0,
                    "eco_timeout": 1,
                    "car_charger": False,
                }[capability],
                "direction": "observe" if is_na else "write",
                "frame_hex": frame_for(capability, "write"),
                "verdict": "not_applicable" if is_na else verdict,
                "physical_outcome": "not_applicable"
                if is_na
                else "fail"
                if verdict == "fail"
                else "pass",
            }
        )
    target.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return relative


def _with_xor_checksum(data: bytes) -> bytes:
    checksum = 0
    for byte in data:
        checksum ^= byte
    return data + bytes((checksum,))


def _qualified_run(
    tmp_path: Path,
    route: str,
    run_id: str,
    captured_at: datetime,
    *,
    qualification: str = "pass",
    firmware_version: str = "1.0",
    not_applicable_capability: str | None = None,
) -> dict[str, Any]:
    evidence = _capture_fixture(
        tmp_path,
        route,
        run_id,
        firmware_version=firmware_version,
        captured_at=captured_at.isoformat(),
        session_id=f"session-{run_id}",
        verdict="fail" if qualification == "fail" else "ok",
        not_applicable_capability=not_applicable_capability,
    )
    capabilities = {
        key: _result(evidence, tmp_path, captured_at)
        for key in validator.REQUIRED_WRITE_CAPABILITIES
    }
    if not_applicable_capability:
        absence_evidence = f"tests/hil/fixtures/{run_id}-absence.md"
        absence_path = tmp_path / absence_evidence
        absence_path.parent.mkdir(parents=True, exist_ok=True)
        absence_path.write_text(
            "Independent inspection confirms the control is physically absent.\n",
            encoding="utf-8",
        )
        capabilities[not_applicable_capability] = {
            "status": "not_applicable",
            "rationale": "This hardware revision does not expose this control.",
            "evidence": [absence_evidence],
        }
    if qualification == "fail":
        scenarios = {
            key: _result(evidence, tmp_path, captured_at, status="fail")
            for key in validator.REQUIRED_SCENARIOS
        }
        capabilities = {
            key: _result(evidence, tmp_path, captured_at, status="fail")
            for key in validator.REQUIRED_WRITE_CAPABILITIES
        }
    else:
        scenarios = {
            key: _result(evidence, tmp_path, captured_at)
            for key in validator.REQUIRED_SCENARIOS
        }
    return {
        "run_id": run_id,
        "firmware_version": firmware_version,
        "route": route,
        "captured_at": captured_at.isoformat(),
        "tool_version": "1.0",
        "integration_version": "1.0",
        "build_verification": "verified",
        "capture_completeness": "complete",
        "qualification_status": qualification,
        "session_id": f"session-{run_id}",
        "build_fingerprint": "b" * 64,
        "installed_fingerprint": "b" * 64,
        "checkout_fingerprint": "b" * 64,
        "authorization_context": "production",
        "authorization_context_source": "reviewed_production_session",
        "feature_presence": {
            key: {
                "status": "absent" if key == not_applicable_capability else "present",
                "evidence": [
                    f"tests/hil/fixtures/{run_id}-absence.md"
                    if key == not_applicable_capability
                    else evidence
                ],
                **(
                    {
                        "reviewed_by": "physical-review",
                        "reviewed_at": captured_at.isoformat(),
                        "assurance": "independently_reviewed",
                        "evidence_sha256": _digest_manifest(
                            tmp_path,
                            [f"tests/hil/fixtures/{run_id}-absence.md"],
                        ),
                    }
                    if key == not_applicable_capability
                    else {}
                ),
            }
            for key in validator.REQUIRED_WRITE_CAPABILITIES
        },
        "evidence": [evidence],
        "scenarios": scenarios,
        "write_capabilities": capabilities,
    }


def _matrix(runs: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema_version": 3,
        "generated_at": date.today().isoformat(),
        "migration": {"from_schema_version": 1},
        "revisions": [
            {
                "id": "r600-hw03",
                "model": "ALLPOWERS R600",
                "hardware_version": "0.3",
                "raw_hardware_version": "0x03",
                "privacy_review": "pass",
                "runs": runs,
                "legacy_results": [],
            }
        ],
    }
