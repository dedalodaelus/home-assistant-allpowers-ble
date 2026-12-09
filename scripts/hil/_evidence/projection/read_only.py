"""Project Bronze-specific telemetry evidence through the read-only contract."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from ...api import HAAPIError
from ..contract_proofs import (
    _bronze_capture_bounds,
    _bronze_samples_fresh,
    _bronze_samples_have_numeric_rest_measurement,
    _safe_utc,
)
from .privacy import _safe_read_only_value
from .sources import _read_json, _read_jsonl
from ..schema.common import (
    BINARY_KEYS,
    BRONZE_STATUS_REQUEST,
    PUBLIC_SCHEMA,
    SENSOR_KEYS,
)
from ...trace import _validate_trace_result


def _validate_private_bronze_record(
    bronze: dict[str, Any],
) -> tuple[list[Any], list[Any]]:
    samples = bronze.get("sample_sha256")
    private_samples = bronze.get("samples", [])
    valid_digest_list = (
        isinstance(samples, list)
        and len(samples) == 2
        and all(
            isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
            for value in samples
        )
    )
    if (
        bronze.get("schema_version") != 1
        or bronze.get("step_id") != "read_only_probe"
        or not valid_digest_list
        or type(bronze.get("fresh_verified_samples")) is not bool
        or bronze.get("physical_observation")
        not in {"plausible", "implausible", "unable_to_observe"}
        or not isinstance(private_samples, list)
        or len(private_samples) not in {0, 2}
    ):
        raise HAAPIError("Invalid private Bronze read-only evidence")
    if not isinstance(samples, list):
        raise HAAPIError("Invalid private Bronze sample digests")
    return samples, private_samples


def _project_samples(private_samples: list[Any]) -> tuple[list[dict[str, Any]], bool]:
    public_samples = []
    measurements_valid = _bronze_samples_have_numeric_rest_measurement(private_samples)
    for sample in private_samples:
        sampled_at = (
            _safe_utc(sample.get("sampled_at_utc"))
            if isinstance(sample, dict)
            else None
        )
        if (
            not isinstance(sample, dict)
            or set(sample) != {"sampled_at_utc", "telemetry"}
            or sampled_at is None
            or not isinstance(sample.get("telemetry"), dict)
        ):
            raise HAAPIError("Invalid private Bronze telemetry sample")
        telemetry = {}
        for key in SENSOR_KEYS + BINARY_KEYS:
            record = sample["telemetry"].get(key)
            if not isinstance(record, dict):
                continue
            value = _safe_read_only_value(key, record.get("value"))
            verified = record.get("verified") is True and value is not None
            age = record.get("sample_age_seconds")
            safe_record: dict[str, Any] = {
                "value": value if verified else None,
                "verified": verified,
            }
            if verified and type(age) is int and 0 <= age <= 86_400:
                safe_record["sample_age_seconds"] = age
            telemetry[key] = safe_record
        public_samples.append({"sampled_at_utc": sampled_at, "telemetry": telemetry})
    return public_samples, measurements_valid


def _validate_protocol_metadata(
    protocol: Any,
) -> tuple[str, str | None, str | None, dict[str, Any]]:
    if not isinstance(protocol, dict):
        raise HAAPIError("Invalid private Bronze protocol evidence")
    outcome = protocol.get("outcome", "not_observed")
    if outcome not in {"pass", "inconclusive", "not_observed"}:
        raise HAAPIError("Invalid private Bronze protocol outcome")
    digest = protocol.get("trace_sha256")
    if digest is not None and (
        not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None
    ):
        raise HAAPIError("Invalid private Bronze trace digest")
    route = protocol.get("route")
    if route not in {None, "local_adapter", "active_proxy", "unverified"}:
        raise HAAPIError("Invalid private Bronze route")
    for name in ("session_generation", "status_request_seq", "decoded_response_seq"):
        value = protocol.get(name)
        if value is not None and (type(value) is not int or value < 1):
            raise HAAPIError("Invalid private Bronze protocol reference")
    return outcome, digest, route, protocol


def _load_protocol_trace(
    private: Path, raw_run_id: Any
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], Path]:
    trace_dir = private / "traces" / "bronze_read_only"
    trace_meta = _read_json(trace_dir / "trace.json")
    capture_id = trace_meta.get("capture_id")
    requested_route = trace_meta.get("requested_route")
    if not isinstance(capture_id, str) or not isinstance(requested_route, str):
        raise HAAPIError("Bronze protocol trace identity is incomplete")
    events = _read_jsonl(trace_dir / "events.jsonl")
    frames = _read_jsonl(trace_dir / "frames.jsonl")
    trace = {**trace_meta, "events": events, "frames": frames}
    try:
        _validate_trace_result(
            trace,
            run_id=raw_run_id,
            scenario_id="read_only_snapshot",
            capture_id=capture_id,
            requested_route=requested_route,
            expected_version=2,
        )
    except (HAAPIError, TypeError, ValueError, KeyError) as exc:
        raise HAAPIError("Bronze protocol trace failed validation") from exc
    return trace_meta, events, frames, trace_dir


def _status_transaction(frames: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next(
        (
            frame
            for frame in frames
            if frame.get("direction") == "tx"
            and frame.get("command_type") == "status_request"
            and frame.get("frame_validation") == "validated_tx"
            and isinstance(frame.get("transaction_id"), str)
            and frame["transaction_id"]
        ),
        None,
    )


def _decoded_status_event(
    events: list[dict[str, Any]], status_tx: dict[str, Any] | None
) -> dict[str, Any] | None:
    return next(
        (
            event
            for event in events
            if event.get("event") == "notification_decoded"
            and isinstance(event.get("decoded_packet_types"), list)
            and "StatusData" in event["decoded_packet_types"]
            and status_tx is not None
            and event.get("session_generation") == status_tx.get("session_generation")
            and event.get("seq", 0) > status_tx.get("seq", 0)
        ),
        None,
    )


def _status_write_event(
    events: list[dict[str, Any]],
    status_tx: dict[str, Any] | None,
    decoded: dict[str, Any] | None,
) -> dict[str, Any] | None:
    return next(
        (
            event
            for event in events
            if event.get("event") == "write_ok"
            and status_tx is not None
            and event.get("session_generation") == status_tx.get("session_generation")
            and event.get("transaction_id") == status_tx.get("transaction_id")
            and event.get("seq", 0) > status_tx.get("seq", 0)
            and decoded is not None
        ),
        None,
    )


def _protocol_binding_valid(
    protocol: dict[str, Any],
    protocol_digest: str | None,
    trace_meta: dict[str, Any],
    trace_dir: Path,
    status_tx: dict[str, Any] | None,
    decoded: dict[str, Any] | None,
    status_write_ok: dict[str, Any] | None,
) -> bool:
    return bool(
        trace_meta.get("complete") is True
        and trace_meta.get("dropped_events", 0) == 0
        and trace_meta.get("dropped_frames", 0) == 0
        and trace_meta.get("observed_route") in {"local_adapter", "active_proxy"}
        and status_tx is not None
        and status_tx.get("hex", "").lower() == BRONZE_STATUS_REQUEST
        and protocol.get("status_request_hex", "").lower() == BRONZE_STATUS_REQUEST
        and decoded is not None
        and status_write_ok is not None
        and hashlib.sha256((trace_dir / "trace.json").read_bytes()).hexdigest()
        == protocol_digest
        and protocol.get("route") == trace_meta.get("observed_route")
        and protocol.get("session_generation") == status_tx.get("session_generation")
        and protocol.get("status_request_seq") == status_tx.get("seq")
        and protocol.get("status_write_ok_seq") == status_write_ok.get("seq")
        and protocol.get("decoded_response_seq") == decoded.get("seq")
    )


def _validate_status_freshness(
    bronze: dict[str, Any],
    private_samples: list[Any],
    protocol_pass: bool,
    trace_events: list[dict[str, Any]],
    decoded_event: dict[str, Any] | None,
) -> Any:
    status_freshness = bronze.get("status_freshness")
    if status_freshness is None:
        return None
    capture_bounds = _bronze_capture_bounds(
        trace_events,
        response_seq=decoded_event.get("seq")
        if isinstance(decoded_event, dict)
        else None,
        session_generation=(
            decoded_event.get("session_generation")
            if isinstance(decoded_event, dict)
            else None
        ),
    )
    if (
        not protocol_pass
        or not _bronze_samples_fresh(
            private_samples,
            status_evidence=status_freshness,
            status_event=decoded_event,
        )
        or capture_bounds
        != (
            status_freshness.get("capture_started_seq"),
            status_freshness.get("capture_stopped_seq"),
        )
    ):
        raise HAAPIError("Bronze status freshness evidence is unbound")
    return status_freshness


def _public_bronze_record(
    bronze: dict[str, Any],
    samples: list[str],
    public_samples: list[dict[str, Any]],
    samples_fresh: bool,
    protocol: dict[str, Any],
    protocol_outcome: str,
    protocol_digest: str | None,
    protocol_route: str | None,
    protocol_pass: bool,
    status_freshness: Any,
) -> bytes:
    public = {
        "schema_version": PUBLIC_SCHEMA,
        "sample_sha256": samples,
        "samples": public_samples,
        "fresh_verified_samples": bool(
            bronze["fresh_verified_samples"] and samples_fresh
        ),
        "status_freshness": (
            {**status_freshness, "capture_id": None}
            if protocol_pass and isinstance(status_freshness, dict)
            else None
        ),
        "physical_observation": bronze["physical_observation"],
        "protocol_probe": "verified" if protocol_pass else protocol_outcome,
        "protocol_trace_sha256": protocol_digest if protocol_pass else None,
        "protocol_status_request_hex": BRONZE_STATUS_REQUEST if protocol_pass else None,
        "protocol_route": protocol_route if protocol_pass else None,
        "protocol_session_generation": protocol.get("session_generation")
        if protocol_pass
        else None,
        "protocol_status_request_seq": protocol.get("status_request_seq")
        if protocol_pass
        else None,
        "protocol_status_write_ok_seq": protocol.get("status_write_ok_seq")
        if protocol_pass
        else None,
        "protocol_decoded_response_seq": protocol.get("decoded_response_seq")
        if protocol_pass
        else None,
        "protocol_capture_id": None,
        "protocol_evidence": [],
        "qualification_status": "inconclusive",
    }
    return (json.dumps(public, sort_keys=True, indent=2) + "\n").encode()


def _project_bronze_read_only(private: Path, raw_run_id: Any) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    bronze_path = private / "tier-bronze-read-only.json"
    if not bronze_path.exists():
        return files
    bronze = _read_json(bronze_path)
    samples, private_samples = _validate_private_bronze_record(bronze)
    public_samples, measurements_valid = _project_samples(private_samples)
    outcome, digest, route, protocol = _validate_protocol_metadata(
        bronze.get("protocol_probe", {})
    )
    protocol_pass = False
    decoded_event = None
    trace_events: list[dict[str, Any]] = []
    if outcome == "pass":
        if protocol.get("trace") != "traces/bronze_read_only" or digest is None:
            raise HAAPIError("Bronze protocol evidence has no safe trace link")
        trace_meta, trace_events, trace_frames, trace_dir = _load_protocol_trace(
            private, raw_run_id
        )
        status_tx = _status_transaction(trace_frames)
        decoded_event = _decoded_status_event(trace_events, status_tx)
        write_ok = _status_write_event(trace_events, status_tx, decoded_event)
        protocol_pass = _protocol_binding_valid(
            protocol, digest, trace_meta, trace_dir, status_tx, decoded_event, write_ok
        )
        if not protocol_pass:
            raise HAAPIError("Bronze protocol evidence binding failed")
    status_freshness = _validate_status_freshness(
        bronze, private_samples, protocol_pass, trace_events, decoded_event
    )
    samples_fresh = measurements_valid and _bronze_samples_fresh(
        public_samples,
        status_evidence=status_freshness,
        status_event=decoded_event,
        allow_missing_source=True,
    )
    files["tier-bronze-read-only.json"] = _public_bronze_record(
        bronze,
        samples,
        public_samples,
        samples_fresh,
        protocol,
        outcome,
        digest,
        route,
        protocol_pass,
        status_freshness,
    )
    return files
