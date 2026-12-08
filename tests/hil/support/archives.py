"""Shared public HIL archive and matrix builders for integration tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
from typing import Any, cast

from scripts.hil.qualification import migrate_v1_to_v3
from scripts.hil.evidence import export_archive
from scripts.hil.storage import write_run, write_scenario_progress
from scripts.hil.trace import _save_private_trace


def _fact(value: Any, source: str, verified: bool = True) -> dict[str, Any]:
    return {"value": value, "source": source, "verified": verified}


def _matrix(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    matrix = migrate_v1_to_v3(
        {
            "schema_version": 1,
            "generated_at": "2026-11-09",
            "retention": "Sanitized public evidence only.",
            "verified_revisions": [
                {
                    "id": "r600-hw03",
                    "model": "ALLPOWERS R600",
                    "hardware_version": "0.3",
                    "raw_hardware_version": "0x03",
                    "privacy_review": "pass",
                    "routes": {},
                    "scenarios": {},
                    "write_capabilities": {},
                }
            ],
        }
    )
    result = path / "qualification_matrix.json"
    result.write_text(json.dumps(matrix, indent=2) + "\n", encoding="utf-8")
    return result


def _write_bronze_review_artifact(
    bronze_reviewable: bool,
    private: Path,
    trace: dict[str, Any],
    run_id: str,
    stamp: str,
    observed_route: str,
    generation: int,
    bronze_protocol_outcome: str,
    bronze_decoded_packet_types: tuple[str, ...],
    bronze_write_completion: str,
    stale_rest_fallback: bool,
    guided_bronze_execution: bool,
    capture_bound_probe: bool,
    status_frame: dict[str, Any],
    decoded_event: dict[str, Any],
    write_completion_event: dict[str, Any],
    status_measurement: dict[str, Any],
) -> None:
    if bronze_reviewable:
        bronze_trace = private / "traces" / "bronze_read_only"
        bronze_trace.mkdir(parents=True)
        _save_private_trace(bronze_trace, trace)
        sample_time = datetime.now(UTC)
        sample = {
            "sampled_at_utc": (
                (
                    sample_time - timedelta(seconds=1)
                    if capture_bound_probe
                    else sample_time
                ).isoformat()
            ),
            "telemetry": {
                "battery": {
                    "value": 50,
                    "verified": True,
                    "source": "ha_rest_entity_state",
                    "sample_age_seconds": 815 if stale_rest_fallback else 5,
                },
                "telemetry_available": {"value": "on", "verified": True},
            },
        }
        second_sample = {
            **sample,
            "sampled_at_utc": (
                (
                    sample_time + timedelta(seconds=1)
                    if capture_bound_probe
                    else sample_time
                ).isoformat()
            ),
            "telemetry": {
                key: (
                    {**record, "sample_age_seconds": 816}
                    if key == "battery" and stale_rest_fallback
                    else record
                )
                for key, record in cast(Any, sample)["telemetry"].items()
            },
        }
        status_freshness = (
            {
                "capture_id": trace["capture_id"],
                "session_generation": generation,
                "status_notification_count_before": 0,
                "status_notification_count_after": 1,
                "decoded_response_seq": decoded_event["seq"],
                "decoded_response_at_utc": stamp,
                "capture_started_seq": 2,
                "capture_stopped_seq": 7,
                "status_measurement": status_measurement,
            }
            if capture_bound_probe
            else None
        )
        (private / "tier-bronze-read-only.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "step_id": "read_only_probe",
                    "sample_sha256": [
                        hashlib.sha256(
                            json.dumps(item, sort_keys=True).encode()
                        ).hexdigest()
                        for item in (sample, second_sample)
                    ],
                    "samples": [sample, second_sample],
                    "fresh_verified_samples": True,
                    "status_freshness": status_freshness,
                    "protocol_probe": {
                        "outcome": bronze_protocol_outcome,
                        "trace": "traces/bronze_read_only",
                        "trace_sha256": hashlib.sha256(
                            (bronze_trace / "trace.json").read_bytes()
                        ).hexdigest(),
                        "route": observed_route,
                        "session_generation": generation,
                        "status_request_seq": status_frame["seq"],
                        "status_write_ok_seq": write_completion_event["seq"],
                        "decoded_response_seq": decoded_event["seq"],
                        "status_request_hex": "a565b1000106010000000000",
                    },
                    "physical_observation": "plausible",
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        if guided_bronze_execution:
            bronze_path = private / "tier-bronze-read-only.json"
            bronze_digest = hashlib.sha256(bronze_path.read_bytes()).hexdigest()
            bronze_artifact = json.loads(bronze_path.read_text(encoding="utf-8"))
            bronze_outcome = (
                "pass"
                if (
                    bronze_protocol_outcome == "pass"
                    and bronze_write_completion == "write_ok"
                    and "StatusData" in bronze_decoded_packet_types
                    and bronze_artifact.get("fresh_verified_samples") is True
                    and bronze_artifact.get("physical_observation") == "plausible"
                )
                else "inconclusive"
            )
            (private / "tier-execution.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "run_id": run_id,
                        "requested_tier": "bronze",
                        "execution_tier": "bronze",
                        "review_state": "pending",
                        "attained_tier": None,
                        "steps": [
                            {
                                "step_id": step_id,
                                "outcome": bronze_outcome,
                                "machine_evidence": [
                                    {
                                        "path": bronze_path.name,
                                        "sha256": bronze_digest,
                                    }
                                ],
                                "human_review": "pending",
                            }
                            for step_id in (
                                "read_only_probe",
                                "physical_plausibility_observation",
                            )
                        ],
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )


def _captured_archive(
    path: Path,
    route: str | list[str],
    firmware: str,
    run_id: str,
    *,
    bronze_reviewable: bool = False,
    bronze_decoded_packet_types: tuple[str, ...] = ("StatusData",),
    bronze_protocol_outcome: str = "pass",
    bronze_write_completion: str = "write_ok",
    stale_rest_fallback: bool = False,
    scenario_progress: bool = True,
    guided_bronze_execution: bool = False,
    started_at: str | None = None,
) -> Path:
    environment: dict[str, Any] = {
        "schema_version": 1,
        "home_assistant": {},
        "runner_host": {},
        "integration": {
            "installed_manifest_version": _fact("1.2.3", "ha_ws_manifest_get"),
            "build_match": _fact("mismatch", "runner_repository_manifest"),
            "runner_checkout_commit": _fact(None, "unknown", False),
        },
    }
    if bronze_reviewable:
        environment["integration"].update(
            build_match=_fact("verified", "runner_build_verification"),
            installed_commit=_fact("a" * 40, "runner_git_checkout"),
            installed_fingerprint=_fact("b" * 64, "ha_ws_hil_build"),
            checkout_fingerprint=_fact("b" * 64, "runner_integration_files"),
        )
    session = {
        "schema_version": 1,
        "run_id": run_id,
        "qualification_status": "inconclusive",
        "mode": "read_only_preflight",
        "scenario_id": "read_only_snapshot",
        "started_at": started_at or "2026-11-09T12:00:00+00:00",
        "device": {
            "model": _fact("R600", "ha_device_registry"),
            "hardware_version": _fact("0.3", "ha_device_registry"),
            "firmware_version": _fact(firmware, "ha_device_registry"),
        },
    }
    if bronze_reviewable:
        session["runtime_capabilities"] = {
            "verified": True,
            "connected": True,
            "status_fresh": True,
            "pending_transaction": False,
            "capabilities": {"read_telemetry": True},
        }
    private = write_run(path, f"run-{run_id}", environment, session)
    if scenario_progress:
        write_scenario_progress(
            private,
            run_id,
            "read_only_snapshot",
            "a" * 64,
            [{"step_id": "route_evidence", "outcome": "pass"}],
        )
    stamp = (
        datetime.now(UTC).isoformat()
        if bronze_reviewable
        else "2026-11-09T12:00:00+00:00"
    )
    generation = 7 if bronze_reviewable else 1
    common = {
        "schema_version": 2,
        "run_id": run_id,
        "scenario_id": "read_only_snapshot",
        "layer": "gatt_api",
        "session_generation": generation,
        "observed_route": route,
    }
    routes = [route] if isinstance(route, str) else route
    for index, observed_route in enumerate(routes, 1):
        route_proof = (
            {
                "backend_kind": "bluez",
                "evidence": "bluez_device_path",
                "adapter_id": "hci0",
            }
            if observed_route == "local_adapter"
            else {
                "backend_kind": "esphome",
                "evidence": "esphome_scanner_binding",
                "proxy_id": f"proxy-opaque-{index}",
            }
        )
        route_event = {
            **common,
            "seq": 1,
            "utc": stamp,
            "elapsed_ms": 0.0,
            "event": "route_observed",
            "observed_route": observed_route,
            **route_proof,
        }
        notification = {
            **common,
            "seq": 2,
            "utc": stamp,
            "elapsed_ms": 1.0,
            "event": "notification_received",
            "observed_route": observed_route,
        }
        frame = {
            **notification,
            "direction": "rx",
            "command_type": "unknown",
            "frame_validation": "unvalidated_chunk",
            "hex": "aa55",
        }
        trace = {
            "schema_version": 2,
            "capture_scope": "runtime_entry",
            "capture_id": f"capture-{run_id}-{index}",
            "run_id": run_id,
            "scenario_id": "read_only_snapshot",
            "requested_route": "auto" if len(routes) > 1 else observed_route,
            "capture_layer": "gatt_api_not_rf",
            "private_raw_bytes": True,
            "has_gatt_frames": True,
            "closed": True,
            "expired": False,
            "termination_reason": "requested_stop",
            "qualification_allowed": False,
            "observed_route": observed_route,
            "complete": True,
            "dropped_events": 0,
            "dropped_frames": 0,
            "event_count": 2,
            "frame_count": 1,
            "events": [route_event, notification],
            "frames": [frame],
            "route_observations": [
                {
                    "session_generation": generation,
                    "seq": 1,
                    "utc": stamp,
                    "elapsed_ms": 0.0,
                    "observed_route": observed_route,
                    **route_proof,
                }
            ],
        }
        if bronze_reviewable:
            capture_bound_probe = stale_rest_fallback or guided_bronze_execution
            sequence_offset = int(capture_bound_probe)
            status_frame = {
                **common,
                "seq": 2 + sequence_offset,
                "utc": stamp,
                "elapsed_ms": 1.0,
                "event": "write_attempt",
                "direction": "tx",
                "command_type": "status_request",
                "frame_validation": "validated_tx",
                "hex": "a565b1000106010000000000",
                "transaction_id": "bronze-tx-1",
            }
            notification_event = {
                **common,
                "seq": 3 + sequence_offset,
                "utc": stamp,
                "elapsed_ms": 2.0,
                "event": "notification_received",
            }
            write_completion_event = {
                **common,
                "seq": 5 + sequence_offset,
                "utc": stamp,
                "elapsed_ms": 4.0,
                "event": bronze_write_completion,
                "transaction_id": "bronze-tx-1",
            }
            decoded_event = {
                **common,
                "seq": 4 + sequence_offset,
                "utc": stamp,
                "elapsed_ms": 3.0,
                "event": "notification_decoded",
                "decoded_packet_types": list(bronze_decoded_packet_types),
            }
            status_measurement = {
                "battery": 50,
                "input_power": 0,
                "output_power": 0,
                "remaining_time": 0,
            }
            if capture_bound_probe:
                decoded_event["status_measurement"] = status_measurement
            trace["events"] = [
                route_event,
                *(
                    [
                        {
                            **common,
                            "seq": 2,
                            "utc": stamp,
                            "elapsed_ms": 0.5,
                            "event": "capture_started",
                            "capture_id": trace["capture_id"],
                        }
                    ]
                    if capture_bound_probe
                    else []
                ),
                {**status_frame, "direction": "write"},
                notification_event,
                decoded_event,
                *(
                    [write_completion_event]
                    if bronze_write_completion != "missing"
                    else []
                ),
                *(
                    [
                        {
                            **common,
                            "seq": 7,
                            "utc": stamp,
                            "elapsed_ms": 5.0,
                            "event": "capture_stopped",
                            "capture_id": trace["capture_id"],
                            "session_generation": None,
                            "observed_route": "unverified",
                        }
                    ]
                    if capture_bound_probe
                    else []
                ),
            ]
            trace["frames"] = [
                status_frame,
                {
                    **notification_event,
                    "direction": "rx",
                    "command_type": "unknown",
                    "frame_validation": "unvalidated_chunk",
                    "hex": "aa55",
                },
            ]
            trace["event_count"] = len(cast(Any, trace["events"]))
            trace["frame_count"] = 2
        trace_dir = private / "traces" / f"read_only_snapshot_{index}"
        trace_dir.mkdir(parents=True)
        _save_private_trace(trace_dir, trace)
        if bronze_reviewable:
            _write_bronze_review_artifact(
                bronze_reviewable,
                private,
                trace,
                run_id,
                stamp,
                observed_route,
                generation,
                bronze_protocol_outcome,
                bronze_decoded_packet_types,
                bronze_write_completion,
                stale_rest_fallback,
                guided_bronze_execution,
                capture_bound_probe,
                status_frame,
                decoded_event,
                write_completion_event,
                status_measurement,
            )
    return export_archive(path / f"run-{run_id}", confirmed=True)
