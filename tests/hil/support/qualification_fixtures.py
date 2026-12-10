"""Schema-v3 qualification matrices assembled from shared evidence fixtures."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.hil import qualification_validation as validator
from scripts.hil.tiers import evaluate_tiers

from tests.hil.support.qualification_evidence import (
    REVISION,
    _bronze_records,
    _capture,
    _digest,
    _output_result,
    _reviewed,
    _runner_soak_artifact,
    _setting_result,
    _soak_artifact,
    _write_json,
)

__all__ = [
    "_digest",
    "_exclude_feature_contract",
    "_matrix_fixture",
    "_output_result",
    "_reviewed",
    "_runner_soak_artifact",
    "_validate_and_evaluate",
]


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
    revision: dict[str, Any] = dict(REVISION)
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
    tmp_path: Path,
    matrix: dict[str, Any],
    *,
    check_archive_provenance: bool = True,
) -> tuple[list[str], dict[str, Any]]:
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    errors, _ = validator.validate_matrix(
        matrix,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
        check_archive_provenance=check_archive_provenance,
        repo_root=tmp_path,
    )
    return errors, evaluate_tiers(matrix, repo_root=tmp_path)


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
