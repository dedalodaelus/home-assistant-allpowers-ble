"""Trace projection, schema, and route binding contracts."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any, TypedDict

import pytest
from scripts.hil._qualification import context as qualification_context
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import verify_public_archive

from tests.hil.support.guided_setting_archive import _guided_setting_review_archive
from tests.hil.support.import_archive_fixtures import _rewrite_capture_archive


class CaptureScope(TypedDict):
    route: str
    revision_id: str
    firmware_version: str
    run_id: str
    captured_at: str
    session_id: str
    build_fingerprint: str


def test_public_guided_frame_projection_keeps_semantics_and_omits_payload() -> None:
    from scripts.hil.evidence import _public_tier_artifact, _valid_public_tier_artifact

    frame = bytearray.fromhex("a56500b10101000200")
    checksum = 0
    for value in frame[:-1]:
        checksum ^= value
    frame[-1] = checksum
    private_row = {
        "seq": 4,
        "event": "write_attempt",
        "direction": "tx",
        "command_type": "output_control",
        "frame_validation": "validated_tx",
        "session_generation": 2,
        "hex": frame.hex(),
    }
    projected = _public_tier_artifact(
        "frames.jsonl", (json.dumps(private_row) + "\n").encode()
    )

    row = projected["rows"][0]
    assert row["output_states"] == {
        "ac_output": True,
        "dc_output": False,
        "light_output": False,
    }
    assert row["frame_sha256"] == hashlib.sha256(frame).hexdigest()
    assert "hex" not in row
    assert _valid_public_tier_artifact(projected)

    frame[-1] ^= 1
    private_row["hex"] = frame.hex()
    invalid = _public_tier_artifact(
        "frames.jsonl", (json.dumps(private_row) + "\n").encode()
    )
    assert "output_states" not in invalid["rows"][0]

    settings_frame = bytearray.fromhex("a56500b1010202010400")
    checksum = 0
    for value in settings_frame[:-1]:
        checksum ^= value
    settings_frame[-1] = checksum
    private_row.update(
        command_type="settings_control",
        hex=settings_frame.hex(),
    )
    settings = _public_tier_artifact(
        "frames.jsonl", (json.dumps(private_row) + "\n").encode()
    )
    assert settings["rows"][0]["setting_states"] == {
        "eco_mode": True,
        "work_mode": 0,
        "car_charger": False,
        "eco_timeout": 4,
    }
    assert "hex" not in settings["rows"][0]


def test_public_guided_output_evidence_requires_two_restored_cycles() -> None:
    from scripts.hil.evidence import _public_tier_artifact, _valid_public_tier_artifact

    cycles = [
        {
            "initial_state": "off",
            "target_state": "on",
            "change_action_index": 0,
            "restore_action_index": 1,
            "physical_change_outcome": "correct",
            "physical_restore_outcome": "correct",
        },
        {
            "initial_state": "on",
            "target_state": "off",
            "change_action_index": 1,
            "restore_action_index": 2,
            "physical_change_outcome": "correct",
            "physical_restore_outcome": "correct",
        },
    ]
    private = {
        "step_id": "light_output_cycle",
        "outcome": "pass",
        "initial_state": "off",
        "target_state": "on",
        "restored_state": "off",
        "physical_change_outcome": "correct",
        "physical_restore_outcome": "correct",
        "output_cycles": cycles,
        "final_restore_action_index": 3,
        "final_restore_outcome": "correct",
        "actions": [{"outcome": "confirmed", "confirmed": True}] * 4,
    }
    projected = _public_tier_artifact(
        "tier-light_output_cycle.json", json.dumps(private).encode()
    )
    assert projected["output_cycles"] == cycles
    assert _valid_public_tier_artifact(projected)

    malformed = json.loads(json.dumps(private))
    malformed["output_cycles"][1]["restore_action_index"] = 1
    with pytest.raises(HAAPIError, match="output cycle"):
        _public_tier_artifact(
            "tier-light_output_cycle.json", json.dumps(malformed).encode()
        )


def test_reconnect_capture_is_bound_to_source_status_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil import qualification_validation as validation

    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    trace_sha = "a" * 64
    frame = {
        "seq": 5,
        "event": "write_attempt",
        "direction": "tx",
        "command_type": "status_request",
        "frame_validation": "validated_tx",
        "session_generation": 2,
        "payload_omitted": True,
        "frame_sha256": hashlib.sha256(validation.STATUS_REQUEST).hexdigest(),
        "transaction_sha256": "e" * 64,
    }
    trace: dict[str, Any] = {
        "kind": "gatt_trace_metadata",
        "schema_version": 2,
        "scenario_id": "recovery_reconnect",
        "requested_route": "local_adapter",
        "observed_route": "local_adapter",
        "complete": True,
        "event_count": 2,
        "frame_count": 1,
        "dropped_events": 0,
        "dropped_frames": 0,
        "events_sha256": "b" * 64,
        "frames_sha256": "c" * 64,
        "events": [
            {
                "seq": 6,
                "event": "write_ok",
                "utc": "2026-11-09T12:00:01+00:00",
                "elapsed_ms": 10.0,
                "session_generation": 2,
                "observed_route": "local_adapter",
                "transaction_sha256": "e" * 64,
            },
            {
                "seq": 7,
                "event": "notification_decoded",
                "utc": "2026-11-09T12:00:02+00:00",
                "elapsed_ms": 20.0,
                "session_generation": 2,
                "observed_route": "local_adapter",
                "decoded_packet_types": ["StatusData"],
            },
        ],
        "frames": [frame],
    }
    bundle: dict[str, Any] = {
        "artifacts": [
            {
                "artifact_id": "step-01-evidence-01",
                "source_sha256": trace_sha,
                "content": trace,
            },
            {
                "artifact_id": "scenario-checkpoint",
                "source_sha256": "f" * 64,
                "content": {
                    "kind": "scenario_checkpoint",
                    "scenario_id": "recovery_reconnect",
                    "steps": [
                        {
                            "step_id": "recovered_session",
                            "outcome": "pass",
                            "observation": {
                                "session_generation_before": 1,
                                "session_generation_after": 2,
                                "fresh_status_telemetry": True,
                                "trace_complete": True,
                                "route_verified": True,
                                "route": "local_adapter",
                            },
                        }
                    ],
                },
            },
        ]
    }
    execution = {
        "steps": [
            {
                "step_id": "basic_reconnect",
                "machine_evidence_sha256": [trace_sha],
                "machine_evidence": [
                    {
                        "artifact_id": "step-01-evidence-01",
                        "source_sha256": trace_sha,
                    },
                    {
                        "artifact_id": "scenario-checkpoint",
                        "source_sha256": "f" * 64,
                    },
                ],
            }
        ]
    }
    (tmp_path / "tier-artifacts.json").write_text(json.dumps(bundle))
    (tmp_path / "tier-execution.json").write_text(json.dumps(execution))
    scope: CaptureScope = {
        "route": "local_adapter",
        "revision_id": "sample",
        "firmware_version": "1.1",
        "run_id": "archive-sample",
        "captured_at": "2026-11-09T12:00:00+00:00",
        "session_id": "archive-session-sample",
        "build_fingerprint": "d" * 64,
    }
    row = {
        **scope,
        "scenario": "reconnect_failover",
        "operation_id": "reconnect_failover",
        "direction": "write",
        "frame_hex": validation.STATUS_REQUEST.hex(),
        "verdict": "ok",
        "physical_outcome": "pass",
        "source_trace_sha256": trace_sha,
        "source_frame_sha256": frame["frame_sha256"],
        "source_transaction_sha256": frame["transaction_sha256"],
        "source_frame_seq": 5,
        "source_step_id": "basic_reconnect",
        "session_generation": 2,
    }
    (tmp_path / "reconnect.jsonl").write_text(json.dumps(row) + "\n")
    evidence = [
        "tier-artifacts.json",
        "tier-execution.json",
        "reconnect.jsonl",
    ]

    assert validation._has_bound_capture(
        evidence,
        **scope,
        result_key="reconnect_failover",
        capability=False,
        expected_verdict="ok",
    )
    trace["events"] = trace["events"][:1]
    trace["event_count"] = 1
    (tmp_path / "tier-artifacts.json").write_text(json.dumps(bundle))
    assert not validation._has_bound_capture(
        evidence,
        **scope,
        result_key="reconnect_failover",
        capability=False,
        expected_verdict="ok",
    )
    trace["events"] = [
        {
            **trace["events"][0],
            "seq": 4,
            "event": "notification_decoded",
            "decoded_packet_types": ["StatusData"],
        },
        {
            **trace["events"][0],
            "seq": 6,
            "event": "write_ok",
        },
    ]
    trace["event_count"] = 2
    (tmp_path / "tier-artifacts.json").write_text(json.dumps(bundle))
    assert not validation._has_bound_capture(
        evidence,
        **scope,
        result_key="reconnect_failover",
        capability=False,
        expected_verdict="ok",
    )
    trace["events"] = [
        {
            **trace["events"][1],
            "seq": 6,
            "event": "write_ok",
        },
        {
            **trace["events"][0],
            "seq": 7,
            "event": "notification_decoded",
        },
    ]
    checkpoint = bundle["artifacts"][1]["content"]["steps"][0]["observation"]
    checkpoint["session_generation_before"] = 2
    (tmp_path / "tier-artifacts.json").write_text(json.dumps(bundle))
    assert not validation._has_bound_capture(
        evidence,
        **scope,
        result_key="reconnect_failover",
        capability=False,
        expected_verdict="ok",
    )


def test_public_guided_trace_binds_sanitized_events_and_frames() -> None:
    from scripts.hil.evidence import _public_tier_artifact, _valid_public_tier_artifact

    frame = bytearray.fromhex("a56500b10101000200")
    checksum = 0
    for value in frame[:-1]:
        checksum ^= value
    frame[-1] = checksum
    transaction_id = "public-output-transaction"
    transaction_sha256 = hashlib.sha256(transaction_id.encode()).hexdigest()
    event_rows = [
        {
            "seq": seq,
            "event": event,
            "utc": f"2026-11-09T12:00:0{seq}+00:00",
            "elapsed_ms": seq * 100,
            "session_generation": 2,
            "observed_route": "local_adapter",
            "transaction_kind": "output",
            **(
                {
                    "transaction_id": transaction_id,
                    **(
                        {"reason": "matching_validated_telemetry"}
                        if event == "transaction_confirmed"
                        else {}
                    ),
                }
                if event != "notification_decoded"
                else {}
            ),
        }
        for seq, event in enumerate(
            (
                "write_attempt",
                "transaction_submitted",
                "transaction_confirmed",
                "notification_decoded",
            ),
            1,
        )
    ]
    event_rows[-1]["decoded_packet_types"] = ["StatusData"]
    frame_rows = [
        {
            "seq": 1,
            "event": "write_attempt",
            "direction": "tx",
            "command_type": "output_control",
            "frame_validation": "validated_tx",
            "session_generation": 2,
            "transaction_id": transaction_id,
            "hex": frame.hex(),
        }
    ]
    trace = {
        "schema_version": 2,
        "scenario_id": "output_ac_cycle",
        "requested_route": "local_adapter",
        "observed_route": "local_adapter",
        "complete": True,
        "event_count": len(event_rows),
        "frame_count": len(frame_rows),
        "dropped_events": 0,
        "dropped_frames": 0,
    }
    projected = _public_tier_artifact(
        "trace.json",
        json.dumps(trace).encode(),
        trace_files={
            "events.jsonl": b"".join(
                (json.dumps(row) + "\n").encode() for row in event_rows
            ),
            "frames.jsonl": b"".join(
                (json.dumps(row) + "\n").encode() for row in frame_rows
            ),
        },
    )

    assert _valid_public_tier_artifact(projected)
    assert projected["events_sha256"]
    assert projected["frames_sha256"]
    assert projected["events"][-1]["decoded_packet_types"] == ["StatusData"]
    assert projected["frames"][0]["frame_sha256"] == hashlib.sha256(frame).hexdigest()
    assert projected["frames"][0]["event"] == "write_attempt"
    from scripts.hil.review_wizard import _has_trace_operation

    action = {
        "session_generation": 2,
        "transaction": {
            "kind": "output",
            "session_generation": 2,
            "transaction_sha256": transaction_sha256,
            "write_seq": 1,
            "submitted_seq": 2,
            "confirmed_seq": 3,
        },
        "trace_evidence_sha256": ["e" * 64],
    }
    assert _has_trace_operation(
        action,
        {"e" * 64: projected},
        feature="ac_output",
        state="on",
        route="local_adapter",
    )
    assert not _has_trace_operation(
        action,
        {"e" * 64: projected},
        feature="ac_output",
        state="on",
        route="active_proxy",
    )
    unrelated_confirmation = {
        **projected,
        "events": [dict(row) for row in projected["events"]],
    }
    unrelated_confirmation["events"][2]["transaction_sha256"] = "0" * 64
    assert not _has_trace_operation(
        action,
        {"e" * 64: unrelated_confirmation},
        feature="ac_output",
        state="on",
        route="local_adapter",
    )
    setting_trace = {
        "kind": "gatt_trace_metadata",
        "observed_route": "local_adapter",
        "complete": True,
        "dropped_events": 0,
        "dropped_frames": 0,
        "transaction_id": "public-setting-transaction",
        "frames": [
            {
                "seq": 4,
                "event": "write_attempt",
                "direction": "tx",
                "command_type": "settings_control",
                "frame_validation": "validated_tx",
                "session_generation": 2,
                "frame_sha256": "f" * 64,
                "transaction_sha256": hashlib.sha256(
                    b"public-setting-transaction"
                ).hexdigest(),
                "setting_states": {
                    "eco_mode": True,
                    "work_mode": 0,
                    "eco_timeout": 4,
                    "car_charger": False,
                },
            }
        ],
        "events": [
            {
                "seq": seq,
                "event": event,
                "session_generation": 2,
                "observed_route": "local_adapter",
                "transaction_kind": "settings",
                "transaction_sha256": hashlib.sha256(
                    b"public-setting-transaction"
                ).hexdigest(),
                **(
                    {"transaction_reason": "matching_validated_telemetry"}
                    if event == "transaction_confirmed"
                    else {}
                ),
            }
            for seq, event in (
                (4, "write_attempt"),
                (5, "transaction_submitted"),
                (6, "transaction_confirmed"),
            )
        ],
    }
    setting_action = {
        "session_generation": 2,
        "transaction": {
            "kind": "settings",
            "session_generation": 2,
            "transaction_sha256": hashlib.sha256(
                b"public-setting-transaction"
            ).hexdigest(),
            "write_seq": 4,
            "submitted_seq": 5,
            "confirmed_seq": 6,
        },
        "trace_evidence_sha256": ["f" * 64],
    }
    assert _has_trace_operation(
        setting_action,
        {"f" * 64: setting_trace},
        feature="eco_mode",
        state=True,
        route="local_adapter",
    )
    assert not _has_trace_operation(
        setting_action,
        {"f" * 64: setting_trace},
        feature="eco_mode",
        state=False,
        route="local_adapter",
    )


def test_schema_v3_validates_normalized_frame_against_imported_artifact_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil import qualification_validation as validation
    from scripts.hil.evidence import _public_tier_artifact

    frame = bytearray.fromhex("a56500b10101000200")
    checksum = 0
    for value in frame[:-1]:
        checksum ^= value
    frame[-1] = checksum
    transaction_id = "sample-output-transaction"
    transaction_sha256 = hashlib.sha256(transaction_id.encode()).hexdigest()
    frame_content = (
        json.dumps(
            {
                "seq": 4,
                "event": "write_attempt",
                "direction": "tx",
                "command_type": "output_control",
                "frame_validation": "validated_tx",
                "session_generation": 2,
                "transaction_id": transaction_id,
                "hex": frame.hex(),
            }
        )
        + "\n"
    ).encode()
    events_content = (
        b"\n".join(
            json.dumps(
                {
                    "seq": seq,
                    "event": event,
                    "utc": f"2026-11-09T12:00:0{seq}+00:00",
                    "elapsed_ms": seq * 100,
                    "session_generation": 2,
                    "observed_route": "local_adapter",
                    "transaction_kind": "output",
                    "transaction_id": transaction_id,
                    **(
                        {"reason": "matching_validated_telemetry"}
                        if event == "transaction_confirmed"
                        else {}
                    ),
                }
            ).encode()
            for seq, event in (
                (4, "write_attempt"),
                (5, "transaction_submitted"),
                (6, "transaction_confirmed"),
            )
        )
        + b"\n"
    )
    trace = _public_tier_artifact(
        "trace.json",
        json.dumps(
            {
                "schema_version": 2,
                "scenario_id": "output_ac_cycle",
                "requested_route": "local_adapter",
                "observed_route": "local_adapter",
                "complete": True,
                "event_count": 3,
                "frame_count": 1,
                "dropped_events": 0,
                "dropped_frames": 0,
            }
        ).encode(),
        trace_files={"events.jsonl": events_content, "frames.jsonl": frame_content},
    )
    trace_sha = "a" * 64
    step_sha = "b" * 64
    bundle_path = "tests/hil/fixtures/sample/runs/archive-sample/tier-artifacts.json"
    execution_path = "tests/hil/fixtures/sample/runs/archive-sample/tier-execution.json"
    capture_path = "tests/hil/fixtures/sample/runs/archive-sample/review.jsonl"
    bundle = {
        "artifacts": [
            {
                "artifact_id": "step-01-evidence-01",
                "source_sha256": trace_sha,
                "content": trace,
            },
            {
                "artifact_id": "step-01-evidence-02",
                "source_sha256": step_sha,
                "content": {
                    "kind": "guided_step_evidence",
                    "step_id": "ac_output_cycle",
                    "outcome": "pass",
                    "target_state": "on",
                    "initial_state": "off",
                    "physical_change_outcome": "correct",
                    "physical_restore_outcome": "correct",
                    "output_cycles": [
                        {
                            "initial_state": "off",
                            "target_state": "on",
                            "change_action_index": 0,
                            "restore_action_index": 1,
                            "physical_change_outcome": "correct",
                            "physical_restore_outcome": "correct",
                        },
                        {
                            "initial_state": "on",
                            "target_state": "off",
                            "change_action_index": 1,
                            "restore_action_index": 2,
                            "physical_change_outcome": "correct",
                            "physical_restore_outcome": "correct",
                        },
                    ],
                    "final_restore_action_index": 3,
                    "final_restore_outcome": "correct",
                    "actions": [
                        {
                            "outcome": "confirmed",
                            "confirmed": True,
                            "trace_valid": True,
                            "trace_complete": True,
                            "route": "local_adapter",
                            "session_generation": 2,
                            "transaction": {
                                "kind": "output",
                                "session_generation": 2,
                                "transaction_sha256": transaction_sha256,
                                "write_seq": 4,
                                "submitted_seq": 5,
                                "confirmed_seq": 6,
                            },
                            "trace_evidence_sha256": [trace_sha],
                        }
                    ],
                },
            },
        ]
    }
    execution = {
        "steps": [
            {
                "step_id": "ac_output_cycle",
                "authorization_context": "production",
                "authorization_context_source": "runtime_production_authorized",
                "machine_evidence_sha256": [trace_sha],
                "machine_evidence": [
                    {"artifact_id": "step-01-evidence-02", "source_sha256": step_sha}
                ],
            }
        ]
    }
    for relative, content in (
        (bundle_path, bundle),
        (execution_path, execution),
    ):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding="utf-8")
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    scope = {
        "route": "local_adapter",
        "revision_id": "sample",
        "model": "ALLPOWERS R600",
        "hardware_revision": "0.3",
        "firmware_version": "1.1",
        "run_id": "archive-sample",
        "captured_at": "2026-11-09T12:00:00+00:00",
        "session_id": "archive-session-sample",
        "build_fingerprint": "c" * 64,
    }
    row = {
        **scope,
        "capability": "ac_output",
        "operation_id": "ac_output",
        "action_stage": "transition",
        "requested_state": True,
        "direction": "write",
        "verdict": "ok",
        "physical_outcome": "pass",
        "session_generation": 2,
        "source_trace_sha256": trace_sha,
        "source_frame_sha256": hashlib.sha256(frame).hexdigest(),
        "source_transaction_sha256": transaction_sha256,
        "source_frame_seq": 4,
        "source_step_id": "ac_output_cycle",
        "source_action_index": 0,
    }

    assert validation._valid_public_frame_capture(
        row,
        [bundle_path, execution_path, capture_path],
        scope=scope,
        feature="ac_output",
        requested_state=True,
        action_stage="transition",
    )
    # This refactor preserves the previous numeric equality semantics. Tightening
    # evidence generations to exact integers would be a separate policy change.
    row["session_generation"] = 2.0
    assert validation._valid_public_frame_capture(
        row,
        [bundle_path, execution_path, capture_path],
        scope=scope,
        feature="ac_output",
        requested_state=True,
        action_stage="transition",
    )
    row["session_generation"] = 2
    row["source_transaction_sha256"] = "e" * 64
    assert not validation._valid_public_frame_capture(
        row,
        [bundle_path, execution_path, capture_path],
        scope=scope,
        feature="ac_output",
        requested_state=True,
        action_stage="transition",
    )
    row["source_transaction_sha256"] = transaction_sha256
    execution["steps"][0]["authorization_context"] = "experimental_hil"
    execution["steps"][0]["authorization_context_source"] = "experimental_hil_grant"
    execution_file = tmp_path / execution_path
    execution_file.write_text(json.dumps(execution), encoding="utf-8")
    assert not validation._valid_public_frame_capture(
        row,
        [bundle_path, execution_path, capture_path],
        scope=scope,
        feature="ac_output",
        requested_state=True,
        action_stage="transition",
    )
    execution["steps"][0]["authorization_context"] = "production"
    execution["steps"][0]["authorization_context_source"] = (
        "runtime_production_authorized"
    )
    execution_file.write_text(json.dumps(execution), encoding="utf-8")
    row["source_frame_sha256"] = "d" * 64
    assert not validation._valid_public_frame_capture(
        row,
        [bundle_path, execution_path, capture_path],
        scope=scope,
        feature="ac_output",
        requested_state=True,
        action_stage="transition",
    )


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("verified", "Invalid public runtime capabilities"),
        ("features", "Invalid public runtime capabilities"),
        ("hardware_revision", "Invalid public runtime capabilities"),
    ],
)
def test_public_verifier_rejects_invalid_identity_runtime_schema(
    tmp_path: Path, mutation: str, expected_error: str
) -> None:
    archive = _guided_setting_review_archive(
        tmp_path / "source", safe_disabled_car_charger=True
    )
    with zipfile.ZipFile(archive) as source:
        public_session = json.loads(source.read("public/session.json"))
    runtime = public_session["data"]["runtime_capabilities"]
    if mutation == "verified":
        runtime["verified"] = "yes"
    elif mutation == "features":
        runtime["features"]["car_charger"]["unexpected"] = True
    else:
        runtime["hardware_revision"] = None
    rewritten = _rewrite_capture_archive(
        archive,
        tmp_path / f"invalid-identity-runtime-{mutation}.zip",
        capture_updates={},
        member_updates={
            "session.json": (json.dumps(public_session, sort_keys=True) + "\n").encode()
        },
    )
    with pytest.raises(HAAPIError, match=expected_error):
        verify_public_archive(rewritten)
