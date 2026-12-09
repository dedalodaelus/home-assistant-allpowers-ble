"""Pure evidence predicates for timestamps and correlated transaction proofs."""

from __future__ import annotations

from datetime import UTC, datetime
import math
from typing import Any, TypeGuard


def _positive_int(value: Any) -> TypeGuard[int]:
    return type(value) is int and value >= 1


def _verified_transaction_references(
    transaction: Any,
    events: dict[int, dict[str, Any]],
    frames: dict[int, dict[str, Any]],
) -> list[int]:
    """Return event sequences proving a validated, command-matched TX."""
    if not isinstance(transaction, dict):
        return []
    kind = transaction.get("kind")
    expected_kind = (
        "output" if transaction.get("command_type") == "output_control" else "settings"
    )
    if kind != expected_kind or transaction.get("command_type") not in {
        "output_control",
        "settings_control",
    }:
        return []
    transaction_id = transaction.get("transaction_id")
    generation = transaction.get("session_generation")
    write_seq, submitted_seq, confirmed_seq = (
        transaction.get("write_seq"),
        transaction.get("submitted_seq"),
        transaction.get("confirmed_seq"),
    )
    if (
        not isinstance(transaction_id, str)
        or not transaction_id
        or type(generation) is not int
        or not _positive_int(write_seq)
        or not _positive_int(submitted_seq)
        or not _positive_int(confirmed_seq)
        or not write_seq < submitted_seq < confirmed_seq
    ):
        return []
    write = events.get(write_seq)
    submitted = events.get(submitted_seq)
    confirmed = events.get(confirmed_seq)
    if (
        not isinstance(write, dict)
        or not isinstance(submitted, dict)
        or not isinstance(confirmed, dict)
    ):
        return []
    if not (
        write.get("event") == "write_attempt"
        and submitted.get("event") == "transaction_submitted"
        and confirmed.get("event") == "transaction_confirmed"
        and all(
            row.get("transaction_id") == transaction_id
            for row in (write, submitted, confirmed)
        )
        and all(
            row.get("session_generation") == generation
            for row in (write, submitted, confirmed)
        )
        and submitted.get("transaction_kind") == kind
        and confirmed.get("reason") == "matching_validated_telemetry"
    ):
        return []
    frame = frames.get(write_seq)
    if not isinstance(frame, dict) or not (
        frame.get("direction") == "tx"
        and frame.get("frame_validation") == "validated_tx"
        and frame.get("command_type") == transaction["command_type"]
        and frame.get("session_generation") == generation
        and frame.get("transaction_id") == transaction_id
        and frame.get("event") == "write_attempt"
    ):
        return []
    return [write_seq, submitted_seq, confirmed_seq]


def _safe_utc(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    offset = parsed.utcoffset()
    if offset is None or offset.total_seconds() != 0:
        return None
    return parsed.isoformat(timespec="microseconds")


def _bronze_numeric_measurements(
    telemetry: Any, *, allow_missing_source: bool = False
) -> list[dict[str, Any]]:
    if not isinstance(telemetry, dict):
        return []
    return [
        record
        for key, record in telemetry.items()
        if key in {"battery", "input_power", "output_power", "remaining_time"}
        and isinstance(record, dict)
        and record.get("verified") is True
        and type(record.get("value")) in {int, float}
        and math.isfinite(record["value"])
        and (
            record.get("source") == "ha_rest_entity_state"
            or allow_missing_source
            and "source" not in record
        )
    ]


def _bronze_samples_have_numeric_rest_measurement(
    samples: Any, *, allow_missing_source: bool = False
) -> bool:
    return bool(
        isinstance(samples, list)
        and len(samples) == 2
        and all(
            isinstance(sample, dict)
            and _bronze_numeric_measurements(
                sample.get("telemetry"), allow_missing_source=allow_missing_source
            )
            for sample in samples
        )
    )


def _bronze_samples_fresh(
    samples: list[Any],
    *,
    status_evidence: Any = None,
    status_event: Any = None,
    allow_missing_source: bool = False,
) -> bool:
    if not _bronze_samples_have_numeric_rest_measurement(
        samples, allow_missing_source=allow_missing_source
    ):
        return False
    has_recent_rest_sample = True
    for sample in samples:
        telemetry = sample["telemetry"]
        numeric_measurements = _bronze_numeric_measurements(
            telemetry, allow_missing_source=allow_missing_source
        )
        available = telemetry.get("telemetry_available")
        if (
            not isinstance(available, dict)
            or available.get("verified") is not True
            or available.get("value") != "on"
        ):
            return False
        has_recent_rest_sample = has_recent_rest_sample and any(
            type(record.get("sample_age_seconds")) is int
            and 0 <= record["sample_age_seconds"] <= 60
            for record in numeric_measurements
        )
    if has_recent_rest_sample:
        return True
    if (
        not isinstance(status_evidence, dict)
        or set(status_evidence)
        != {
            "capture_id",
            "session_generation",
            "status_notification_count_before",
            "status_notification_count_after",
            "decoded_response_seq",
            "decoded_response_at_utc",
            "capture_started_seq",
            "capture_stopped_seq",
            "status_measurement",
        }
        or not isinstance(status_event, dict)
        or status_event.get("event")
        not in {"notification_decoded", "status_data_decoded"}
        or status_event.get("session_generation")
        != status_evidence.get("session_generation")
        or status_event.get("seq") != status_evidence.get("decoded_response_seq")
        or status_event.get("capture_id")
        not in {None, status_evidence.get("capture_id")}
        or status_event.get("utc") != status_evidence.get("decoded_response_at_utc")
        or status_evidence.get("status_notification_count_after", 0)
        <= status_evidence.get("status_notification_count_before", 0)
        or type(status_evidence.get("session_generation")) is not int
        or not 1 <= status_evidence["session_generation"] <= 1_000_000
        or type(status_evidence.get("status_notification_count_before")) is not int
        or type(status_evidence.get("status_notification_count_after")) is not int
        or not 0
        <= status_evidence["status_notification_count_before"]
        < status_evidence["status_notification_count_after"]
        <= 1_000_000_000
        or type(status_evidence.get("decoded_response_seq")) is not int
        or status_evidence["decoded_response_seq"] < 1
        or not isinstance(status_evidence.get("capture_id"), str)
        or type(status_evidence.get("capture_started_seq")) is not int
        or type(status_evidence.get("capture_stopped_seq")) is not int
        or not status_evidence["capture_started_seq"]
        < status_evidence["decoded_response_seq"]
        < status_evidence["capture_stopped_seq"]
    ):
        return False
    measurements = status_event.get("status_measurement")
    if (
        not isinstance(measurements, dict)
        or set(measurements)
        != {"battery", "input_power", "output_power", "remaining_time"}
        or any(type(value) is not int or value < 0 for value in measurements.values())
        or measurements["battery"] > 100
        or any(value > 65_535 for value in measurements.values())
        or measurements != status_evidence.get("status_measurement")
    ):
        return False
    sample_times = [_parse_utc(sample.get("sampled_at_utc")) for sample in samples]
    if (
        sample_times[0] is None
        or sample_times[1] is None
        or not sample_times[0] < sample_times[1]
        or (sample_times[1] - sample_times[0]).total_seconds() > 60
    ):
        return False
    measurement_keys = {
        "battery": "battery",
        "input_power": "input_power",
        "output_power": "output_power",
        "remaining_time": "remaining_time",
    }
    for sample in samples:
        telemetry = sample["telemetry"]
        matched = False
        for sensor_key, protocol_key in measurement_keys.items():
            record = telemetry.get(sensor_key)
            if not isinstance(record, dict) or record.get("verified") is not True:
                continue
            value = record.get("value")
            if (
                type(value) is not int and type(value) is not float
            ) or not math.isfinite(value):
                return False
            if value != measurements[protocol_key]:
                return False
            matched = True
        if not matched:
            return False
    return True


def _bronze_capture_bounds(
    events: Any, *, response_seq: Any, session_generation: Any
) -> tuple[int, int] | None:
    """Return same-capture event boundaries around a decoded response."""
    if not isinstance(events, list):
        return None
    started = [
        row
        for row in events
        if isinstance(row, dict) and row.get("event") == "capture_started"
    ]
    stopped = [
        row
        for row in events
        if isinstance(row, dict) and row.get("event") == "capture_stopped"
    ]
    if (
        len(started) != 1
        or len(stopped) != 1
        or type(started[0].get("seq")) is not int
        or type(stopped[0].get("seq")) is not int
        or type(response_seq) is not int
        or started[0].get("session_generation") != session_generation
        or not started[0]["seq"] < response_seq < stopped[0]["seq"]
    ):
        return None
    return started[0]["seq"], stopped[0]["seq"]


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
