"""Freshness matrix-validation behavior."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.hil import qualification_validation as validator


def test_capture_bound_fresh_telemetry_requires_matching_public_status_event(
    tmp_path: Path,
) -> None:
    samples = []
    measurements = {
        "battery": 50,
        "input_power": 0,
        "output_power": 0,
        "remaining_time": 0,
    }
    for age, timestamp in (
        (815, "2026-11-20T10:00:00+00:00"),
        (816, "2026-11-20T10:00:01+00:00"),
    ):
        telemetry: dict[str, object] = {
            key: {"value": value, "verified": True, "sample_age_seconds": age}
            for key, value in measurements.items()
        }
        telemetry["telemetry_available"] = {"value": "on", "verified": True}
        samples.append({"sampled_at_utc": timestamp, "telemetry": telemetry})
    freshness = {
        "capture_id": "capture-1",
        "session_generation": 7,
        "status_notification_count_before": 0,
        "status_notification_count_after": 1,
        "decoded_response_seq": 4,
        "decoded_response_at_utc": "2026-11-20T10:00:02+00:00",
        "capture_started_seq": 1,
        "capture_stopped_seq": 5,
        "status_measurement": measurements,
    }
    events = [
        {
            "event": "capture_started",
            "capture_id": "capture-1",
            "session_generation": 7,
            "seq": 1,
        },
        {
            "event": "write_attempt",
            "capture_id": "capture-1",
            "session_generation": 7,
            "seq": 2,
        },
        {
            "event": "write_ok",
            "capture_id": "capture-1",
            "session_generation": 7,
            "seq": 3,
        },
        {
            "event": "status_data_decoded",
            "capture_id": "capture-1",
            "session_generation": 7,
            "seq": 4,
            "utc": freshness["decoded_response_at_utc"],
            "status_measurement": measurements,
        },
        {
            "event": "capture_stopped",
            "capture_id": "capture-1",
            "session_generation": 7,
            "seq": 5,
        },
    ]
    bronze = {
        "samples": samples,
        "status_freshness": freshness,
        "protocol_probe": "verified",
        "protocol_capture_id": "capture-1",
        "protocol_session_generation": 7,
        "protocol_status_request_seq": 2,
        "protocol_status_write_ok_seq": 3,
        "protocol_decoded_response_seq": 4,
    }
    (tmp_path / "tier-bronze-read-only.json").write_text(
        json.dumps(bronze),
        encoding="utf-8",
    )
    events_path = tmp_path / "events.jsonl"
    events_path.write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
    )
    item = {"evidence": ["tier-bronze-read-only.json", "events.jsonl"]}

    assert validator._capture_bound_fresh_telemetry(item, tmp_path)
    events_path.write_text(
        "".join(
            json.dumps(
                {**event, "session_generation": 8}
                if event["event"] == "capture_stopped"
                else event
            )
            + "\n"
            for event in events
        ),
        encoding="utf-8",
    )
    assert not validator._capture_bound_fresh_telemetry(item, tmp_path)
    events_path.write_text(
        "".join(
            json.dumps(
                {**event, "capture_id": "different-capture"}
                if event["event"] == "status_data_decoded"
                else event
            )
            + "\n"
            for event in events
        ),
        encoding="utf-8",
    )
    assert not validator._capture_bound_fresh_telemetry(item, tmp_path)


def test_capture_bound_fresh_telemetry_rejects_missing_status_proof(
    tmp_path: Path,
) -> None:
    (tmp_path / "tier-bronze-read-only.json").write_text(
        json.dumps(
            {
                "status_freshness": None,
                "protocol_probe": "verified",
                "protocol_capture_id": "capture-1",
                "protocol_session_generation": 7,
                "protocol_status_request_seq": 2,
                "protocol_status_write_ok_seq": 3,
                "protocol_decoded_response_seq": 4,
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "events.jsonl").write_text("", encoding="utf-8")

    assert not validator._capture_bound_fresh_telemetry(
        {"evidence": ["tier-bronze-read-only.json", "events.jsonl"]}, tmp_path
    )
