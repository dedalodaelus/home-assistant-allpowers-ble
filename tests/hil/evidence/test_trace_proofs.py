"""Exported trace and transaction proof contracts."""

import json
import hashlib
from copy import deepcopy
from pathlib import Path
from typing import Any
import zipfile
import pytest
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import export_archive, verify_public_archive
from scripts.hil.storage import write_run, write_scenario_progress
from scripts.hil.trace import _save_private_trace
from tests.hil.support.export_archive_fixtures import (
    _rewrite_archive_manifest,
    _rewrite_archive_members,
)


def _write_trace_export_fixture(
    tmp_path: Path,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    run_id = "0123456789abcdef"
    private = write_run(
        tmp_path,
        "trace-run",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    route_event = {
        "schema_version": 2,
        "seq": 1,
        "utc": "2026-11-05T00:00:00+00:00",
        "elapsed_ms": 0.0,
        "run_id": run_id,
        "scenario_id": "output_ac_cycle",
        "layer": "gatt_api",
        "session_generation": 1,
        "observed_route": "local_adapter",
        "event": "route_observed",
        "backend_kind": "bluez",
        "evidence": "bluez_device_path",
    }
    event = {
        "schema_version": 2,
        "seq": 2,
        "utc": "2026-11-05T00:00:00+00:00",
        "elapsed_ms": 1.0,
        "run_id": run_id,
        "scenario_id": "output_ac_cycle",
        "layer": "gatt_api",
        "session_generation": 1,
        "observed_route": "local_adapter",
        "event": "write_attempt",
        "transaction_id": "private-tx-id",
        "vendor_private": "do-not-export-token",
    }
    submitted = {
        **{key: value for key, value in event.items() if key != "vendor_private"},
        "seq": 3,
        "event": "transaction_submitted",
        "transaction_kind": "output",
    }
    confirmed = {
        **{key: value for key, value in event.items() if key != "vendor_private"},
        "seq": 4,
        "event": "transaction_confirmed",
        "reason": "matching_validated_telemetry",
    }
    received = {
        **{key: value for key, value in event.items() if key != "vendor_private"},
        "seq": 5,
        "event": "notification_received",
    }
    frame = {
        **{k: v for k, v in event.items() if k != "vendor_private"},
        "direction": "tx",
        "command_type": "output_control",
        "frame_validation": "validated_tx",
        "hex": "a565b1000106010000000000",
    }
    rx_frame = {
        **received,
        "direction": "rx",
        "command_type": "unknown",
        "frame_validation": "unvalidated_chunk",
        "hex": "deadbeef",
    }
    trace: dict[str, Any] = {
        "schema_version": 2,
        "capture_scope": "runtime_entry",
        "capture_id": "capture-private-id",
        "run_id": run_id,
        "scenario_id": "output_ac_cycle",
        "requested_route": "auto",
        "capture_layer": "gatt_api_not_rf",
        "private_raw_bytes": True,
        "has_gatt_frames": True,
        "closed": True,
        "expired": False,
        "termination_reason": "requested_stop",
        "qualification_allowed": False,
        "observed_route": "local_adapter",
        "complete": True,
        "dropped_events": 0,
        "dropped_frames": 0,
        "event_count": 5,
        "frame_count": 2,
        "events": [route_event, event, submitted, confirmed, received],
        "frames": [frame, rx_frame],
        "route_observations": [
            {
                "session_generation": 1,
                "seq": 1,
                "utc": "2026-11-05T00:00:00+00:00",
                "elapsed_ms": 0.0,
                "observed_route": "local_adapter",
                "backend_kind": "bluez",
                "evidence": "bluez_device_path",
                "adapter_id": "hci0",
            }
        ],
    }
    trace_dir = private / "traces" / "output_ac_cycle"
    trace_dir.mkdir(parents=True)
    _save_private_trace(trace_dir, trace)
    cleanup_trace = deepcopy(trace)
    cleanup_trace["capture_id"] = "cleanup-capture-id"
    for record in cleanup_trace["events"] + cleanup_trace["frames"]:
        if record.get("transaction_id"):
            record["transaction_id"] = "private-cleanup-tx-id"
    cleanup_dir = private / "traces" / "output_ac_cycle_cleanup"
    cleanup_dir.mkdir(parents=True)
    _save_private_trace(cleanup_dir, cleanup_trace)
    write_scenario_progress(
        private,
        run_id,
        "output_ac_cycle",
        "a" * 64,
        [
            {
                "step_id": "ac_on",
                "outcome": "pass",
                "trace": "traces/output_ac_cycle",
                "transaction": {
                    "transaction_id": "private-tx-id",
                    "session_generation": 1,
                    "kind": "output",
                    "command_type": "output_control",
                    "write_seq": 2,
                    "submitted_seq": 3,
                    "confirmed_seq": 4,
                },
                "cleanup_trace": "traces/output_ac_cycle_cleanup",
                "cleanup_transaction": {
                    "transaction_id": "private-cleanup-tx-id",
                    "session_generation": 1,
                    "kind": "output",
                    "command_type": "output_control",
                    "write_seq": 2,
                    "submitted_seq": 3,
                    "confirmed_seq": 4,
                },
                "pre_state": "off",
                "post_state": "on",
                "physical_outcome": "yes",
                "started_utc": "2026-11-05T00:00:00+00:00",
                "elapsed_seconds": 1.5,
            }
        ],
    )
    tier_evidence = [
        {
            "path": f"traces/output_ac_cycle/{name}",
            "sha256": hashlib.sha256((trace_dir / name).read_bytes()).hexdigest(),
        }
        for name in ("trace.json", "events.jsonl", "frames.jsonl")
    ]
    (private / "tier-execution.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": run_id,
                "requested_tier": "silver",
                "attained_tier": None,
                "review_state": "pending",
                "steps": [
                    {
                        "step_id": "ac_output_cycle",
                        "outcome": "pass",
                        "machine_evidence": tier_evidence,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    return run_id, trace, cleanup_trace


def test_validated_private_trace_exports_allowlisted_events_and_frame_metadata(
    tmp_path: Path,
) -> None:
    run_id, trace, cleanup_trace = _write_trace_export_fixture(tmp_path)

    archive = export_archive(tmp_path / "trace-run", confirmed=True)
    with zipfile.ZipFile(archive) as evidence:
        archive_names = evidence.namelist()
        assert "public/events.jsonl" in archive_names
        assert "public/frames.jsonl" in archive_names
        combined = b"".join(evidence.read(name) for name in archive_names)
        tier_artifacts = json.loads(evidence.read("public/tier-artifacts.json"))[
            "artifacts"
        ]
        assert {item["content"]["kind"] for item in tier_artifacts} == {
            "gatt_trace_metadata",
            "gatt_events",
            "gatt_frames",
        }
        scenarios = json.loads(evidence.read("public/scenarios.json"))
        assert scenarios["scenario_id"] == "output_ac_cycle"
        assert scenarios["steps"][0]["target"] == "ac_output"
        assert scenarios["steps"][0]["expected"] == "on"
        assert scenarios["steps"][0]["actual"] == "on"
        assert scenarios["steps"][0]["observation"]["pre_state"] == "off"
        assert scenarios["steps"][0]["observation_evidence"] == ["capture-0001:1"]
        assert scenarios["steps"][0]["evidence"] == [
            "capture-0001:2",
            "capture-0001:3",
            "capture-0001:4",
        ]
        assert scenarios["steps"][0]["missing_evidence"] is False
        assert scenarios["steps"][0]["cleanup_evidence"] == [
            "capture-0002:2",
            "capture-0002:3",
            "capture-0002:4",
        ]
        assert scenarios["steps"][0]["cleanup_missing_evidence"] is False
        public_frames = [
            json.loads(line)
            for line in evidence.read("public/frames.jsonl").splitlines()
        ]
        assert public_frames[0]["payload_omitted"] is True
        assert public_frames[0]["frame_validation"] == "validated_tx"
        assert public_frames[1]["direction"] == "rx"
        assert public_frames[1]["command_type"] == "unknown"
        assert public_frames[1]["frame_validation"] == "unvalidated_chunk"
        assert b"capture-0001:2" in evidence.read("public/report.md")
        assert b"Scenario: `output_ac_cycle`" in evidence.read("public/report.md")
        assert b"expected `on`; observed `on`" in evidence.read("public/report.md")
    assert b"do-not-export-token" not in combined
    assert b"a565b1000106010000000000" not in combined
    assert b"deadbeef" not in combined
    assert b"capture-private-id" not in combined
    assert b"private-tx-id" not in combined
    assert b"capture-0001" in combined
    verified = verify_public_archive(archive)
    assert isinstance(verified, dict)
    assert verified["captures"]["complete"] is True

    with zipfile.ZipFile(archive) as source:
        archive_members = {name: source.read(name) for name in source.namelist()}
    base_manifest = json.loads(archive_members["public/manifest.json"])

    duplicate_events = [
        json.loads(line) for line in archive_members["public/events.jsonl"].splitlines()
    ]
    duplicate_events.append(deepcopy(duplicate_events[1]))
    duplicate_frames = [
        json.loads(line) for line in archive_members["public/frames.jsonl"].splitlines()
    ]
    duplicate_frames.append(deepcopy(duplicate_frames[0]))
    duplicate_frames[-1]["command_type"] = "status_request"
    capture_counts = deepcopy(base_manifest["captures"])
    capture_counts["events"] += 1
    capture_counts["frames"] += 1
    capture_row = next(
        row
        for row in capture_counts["by_capture"]
        if row["capture_id"] == "capture-0001"
    )
    capture_row["events"] += 1
    capture_row["frames"] += 1
    ambiguous = tmp_path / "duplicate-public-references.zip"
    _rewrite_archive_members(
        archive,
        ambiguous,
        {
            "events.jsonl": b"".join(
                (json.dumps(row, sort_keys=True) + "\n").encode()
                for row in duplicate_events
            ),
            "frames.jsonl": b"".join(
                (json.dumps(row, sort_keys=True) + "\n").encode()
                for row in duplicate_frames
            ),
        },
        {"captures": capture_counts},
    )
    with pytest.raises(HAAPIError, match="Duplicate HIL event reference"):
        verify_public_archive(ambiguous)

    duplicate_frame_rows = [
        json.loads(line) for line in archive_members["public/frames.jsonl"].splitlines()
    ]
    duplicate_frame_rows.append(deepcopy(duplicate_frame_rows[0]))
    duplicate_frame_rows[-1]["command_type"] = "status_request"
    frame_counts = deepcopy(base_manifest["captures"])
    frame_counts["frames"] += 1
    frame_capture_row = next(
        row for row in frame_counts["by_capture"] if row["capture_id"] == "capture-0001"
    )
    frame_capture_row["frames"] += 1
    duplicate_frame = tmp_path / "duplicate-frame-reference.zip"
    _rewrite_archive_members(
        archive,
        duplicate_frame,
        {
            "frames.jsonl": b"".join(
                (json.dumps(row, sort_keys=True) + "\n").encode()
                for row in duplicate_frame_rows
            )
        },
        {"captures": frame_counts},
    )
    with pytest.raises(HAAPIError, match="Duplicate HIL frame reference"):
        verify_public_archive(duplicate_frame)

    duplicate_capture_counts = deepcopy(base_manifest["captures"])
    duplicate_capture_counts["count"] += 1
    duplicate_capture_counts["by_capture"].append(
        deepcopy(duplicate_capture_counts["by_capture"][0])
    )
    duplicate_capture = tmp_path / "duplicate-capture-summary.zip"
    _rewrite_archive_manifest(
        archive,
        duplicate_capture,
        {"captures": duplicate_capture_counts},
    )
    with pytest.raises(HAAPIError, match="Duplicate HIL capture identity"):
        verify_public_archive(duplicate_capture)

    undeclared_events = [
        json.loads(line) for line in archive_members["public/events.jsonl"].splitlines()
    ]
    undeclared_events[0]["capture_id"] = "capture-9999"
    undeclared = tmp_path / "undeclared-event-capture.zip"
    _rewrite_archive_members(
        archive,
        undeclared,
        {
            "events.jsonl": b"".join(
                (json.dumps(row, sort_keys=True) + "\n").encode()
                for row in undeclared_events
            )
        },
    )
    with pytest.raises(HAAPIError, match="undeclared capture"):
        verify_public_archive(undeclared)

    tampered = tmp_path / "wrong-control-command.zip"
    with zipfile.ZipFile(archive) as source:
        contents = {name: source.read(name) for name in source.namelist()}
    frame_rows = [
        json.loads(line) for line in contents["public/frames.jsonl"].splitlines()
    ]
    frame_rows[0]["command_type"] = "status_request"
    contents["public/frames.jsonl"] = b"".join(
        (json.dumps(row, sort_keys=True) + "\n").encode() for row in frame_rows
    )
    manifest = json.loads(contents["public/manifest.json"])
    frame_manifest = next(
        row for row in manifest["files"] if row["name"] == "frames.jsonl"
    )
    frame_manifest["size"] = len(contents["public/frames.jsonl"])
    frame_manifest["sha256"] = hashlib.sha256(
        contents["public/frames.jsonl"]
    ).hexdigest()
    contents["public/manifest.json"] = (
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    ).encode()
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for name, content in contents.items():
            target.writestr(name, content)
    with pytest.raises(HAAPIError, match="matching validated control frame"):
        verify_public_archive(tampered)

    cleanup_only_root = write_run(
        tmp_path,
        "cleanup-only",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    incomplete_action_trace = deepcopy(trace)
    incomplete_action_trace["complete"] = False
    incomplete_action_trace["dropped_events"] = 1
    action_dir = cleanup_only_root / "traces" / "action"
    action_dir.mkdir(parents=True)
    _save_private_trace(action_dir, incomplete_action_trace)
    cleanup_only_dir = cleanup_only_root / "traces" / "cleanup"
    cleanup_only_dir.mkdir(parents=True)
    _save_private_trace(cleanup_only_dir, cleanup_trace)
    write_scenario_progress(
        cleanup_only_root,
        run_id,
        "output_ac_cycle",
        "b" * 64,
        [
            {
                "step_id": "ac_on",
                "outcome": "pass",
                "trace": "traces/action",
                "transaction": {
                    "transaction_id": "private-tx-id",
                    "session_generation": 1,
                    "kind": "output",
                    "command_type": "output_control",
                    "write_seq": 2,
                    "submitted_seq": 3,
                    "confirmed_seq": 4,
                },
                "cleanup_trace": "traces/cleanup",
                "cleanup_transaction": {
                    "transaction_id": "private-cleanup-tx-id",
                    "session_generation": 1,
                    "kind": "output",
                    "command_type": "output_control",
                    "write_seq": 2,
                    "submitted_seq": 3,
                    "confirmed_seq": 4,
                },
            },
            {
                "step_id": "restore_original",
                "outcome": "pass",
                "trace": "traces/action",
                "cleanup_trace": "traces/cleanup",
                "cleanup_transaction": {
                    "transaction_id": "private-cleanup-tx-id",
                    "session_generation": 1,
                    "kind": "output",
                    "command_type": "output_control",
                    "write_seq": 2,
                    "submitted_seq": 3,
                    "confirmed_seq": 4,
                },
            },
        ],
    )
    cleanup_only_archive = export_archive(tmp_path / "cleanup-only", confirmed=True)
    with zipfile.ZipFile(cleanup_only_archive) as evidence_zip:
        steps = json.loads(evidence_zip.read("public/scenarios.json"))["steps"]
    incomplete_action, cleanup_only_step = steps
    assert incomplete_action["evidence"] == [
        "capture-0001:2",
        "capture-0001:3",
        "capture-0001:4",
    ]
    assert incomplete_action["missing_evidence"] is True
    assert incomplete_action["cleanup_evidence"] == [
        "capture-0002:2",
        "capture-0002:3",
        "capture-0002:4",
    ]
    assert incomplete_action["cleanup_missing_evidence"] is False
    assert cleanup_only_step["evidence"] == []
    assert cleanup_only_step["missing_evidence"] is True
    assert (
        cleanup_only_step["cleanup_evidence"] == incomplete_action["cleanup_evidence"]
    )
    assert cleanup_only_step["cleanup_missing_evidence"] is False


def test_transaction_reference_requires_submission_and_confirmation() -> None:
    from scripts.hil.evidence import _verified_transaction_references

    event = {"transaction_id": "private-id", "session_generation": 1}
    transaction = {
        "transaction_id": "private-id",
        "session_generation": 1,
        "kind": "output",
        "command_type": "output_control",
        "write_seq": 1,
        "submitted_seq": 2,
        "confirmed_seq": 3,
    }
    events = {
        1: {**event, "seq": 1, "event": "write_attempt"},
        2: {
            **event,
            "seq": 2,
            "event": "transaction_submitted",
            "transaction_kind": "output",
        },
        3: {
            **event,
            "seq": 3,
            "event": "transaction_confirmed",
            "reason": "matching_validated_telemetry",
        },
    }
    frames = {
        1: {
            "event": "write_attempt",
            "direction": "tx",
            "frame_validation": "validated_tx",
            "command_type": "output_control",
            "session_generation": 1,
            "transaction_id": "private-id",
        }
    }
    assert _verified_transaction_references(transaction, events, frames) == [1, 2, 3]
    wrong_command = {1: {**frames[1], "command_type": "status_request"}}
    assert _verified_transaction_references(transaction, events, wrong_command) == []
    assert _verified_transaction_references(transaction, events, {}) == []
    del events[3]
    assert _verified_transaction_references(transaction, events, frames) == []
