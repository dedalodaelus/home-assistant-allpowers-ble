"""Validate public tier execution, artifacts, and Bronze proof records."""

from __future__ import annotations

import re
from typing import Any

from ...api import HAAPIError
from ..contract_proofs import _bronze_samples_fresh, _safe_utc
from ..schema.common import (
    BINARY_KEYS,
    BRONZE_STATUS_REQUEST,
    OUTCOMES,
    SENSOR_KEYS,
    TIER_STEP_IDS,
    _is_public_read_only_value,
    _load_public_json,
    _valid_status_measurement,
)
from ..schema.tiers import _valid_public_tier_artifact


def _valid_authorization_context(row: dict[str, Any]) -> bool:
    context = row.get("authorization_context")
    source = row.get("authorization_context_source")
    if context is None:
        return source is None
    if not isinstance(context, str):
        return False
    sources = {
        "production": "runtime_production_authorized",
        "experimental_hil": "experimental_hil_grant",
    }
    expected_source = sources.get(context)
    return expected_source is not None and source == expected_source


def _validate_tier_execution_member(value: dict[str, Any]) -> None:
    expected_tier_keys = {
        "schema_version",
        "requested_tier",
        "attained_tier",
        "review_state",
        "qualification_status",
        "steps",
    }
    if "execution_tier" in value:
        expected_tier_keys.add("execution_tier")
    if (
        set(value) != expected_tier_keys
        or value.get("requested_tier") not in {"bronze", "silver", "gold"}
        or value.get("execution_tier", value.get("requested_tier"))
        not in {"bronze", "silver", "gold"}
        or value.get("attained_tier") is not None
        or value.get("review_state") != "pending"
        or value.get("qualification_status") != "inconclusive"
        or not isinstance(value.get("steps"), list)
        or len(value["steps"]) > 32
    ):
        raise HAAPIError("Invalid public guided tier execution")
    seen_tier_step_ids: set[str] = set()
    for row in value["steps"]:
        hashes = row.get("machine_evidence_sha256") if isinstance(row, dict) else None
        if (
            not isinstance(row, dict)
            or set(row)
            - {
                "step_id",
                "outcome",
                "human_review",
                "authorization_context",
                "authorization_context_source",
                "machine_evidence_sha256",
                "machine_evidence",
                "reason",
                "safe_disable_proof",
            }
            or row.get("step_id") not in TIER_STEP_IDS
            or row.get("outcome")
            not in OUTCOMES | {"blocked", "pending_review", "shared_evidence"}
            or row.get("human_review") not in {None, "pending", "reviewed"}
            or (
                "safe_disable_proof" in row
                and (
                    row.get("step_id") != "car_charger_reversal"
                    or row.get("outcome") != "pending_review"
                    or row.get("reason")
                    != "optional control is safely disabled; pending explicit reviewed exclusion"
                    or row.get("safe_disable_proof")
                    != {
                        "runtime_option_enabled": False,
                        "normal_control_available": False,
                    }
                )
            )
            or (
                "reason" in row
                and (
                    row.get("step_id") != "car_charger_reversal"
                    or row.get("outcome") != "pending_review"
                    or row.get("reason")
                    != "optional control is safely disabled; pending explicit reviewed exclusion"
                    or row.get("safe_disable_proof")
                    != {
                        "runtime_option_enabled": False,
                        "normal_control_available": False,
                    }
                )
            )
            or not _valid_authorization_context(row)
            or not isinstance(hashes, list)
            or not isinstance(row.get("machine_evidence"), list)
            or len(row["machine_evidence"]) > 32
            or len(hashes) > 32
            or any(
                not isinstance(digest, str)
                or re.fullmatch(r"[a-f0-9]{64}", digest) is None
                for digest in hashes
            )
        ):
            raise HAAPIError("Invalid public guided tier step")
        if row["step_id"] in seen_tier_step_ids:
            raise HAAPIError("Duplicate public guided tier step")
        seen_tier_step_ids.add(row["step_id"])
        references = row["machine_evidence"]
        if any(
            not isinstance(reference, dict)
            or set(reference) != {"artifact_id", "source_sha256"}
            or not isinstance(reference.get("artifact_id"), str)
            or re.fullmatch(
                r"step-[0-9]{2}-evidence-[0-9]{2}",
                reference["artifact_id"],
            )
            is None
            or not isinstance(reference.get("source_sha256"), str)
            or re.fullmatch(r"[a-f0-9]{64}", reference["source_sha256"]) is None
            for reference in references
        ) or sorted({item["source_sha256"] for item in references}) != sorted(
            set(hashes)
        ):
            raise HAAPIError("Invalid public guided evidence references")


def _validate_tier_artifact_member(value: dict[str, Any]) -> None:
    if (
        set(value) != {"schema_version", "artifacts"}
        or not isinstance(value.get("artifacts"), list)
        or len(value["artifacts"]) > 1024
    ):
        raise HAAPIError("Invalid public guided artifacts")
    artifact_ids = []
    for artifact in value["artifacts"]:
        try:
            safe_content = (
                isinstance(artifact, dict)
                and isinstance(artifact.get("content"), dict)
                and _valid_public_tier_artifact(artifact["content"])
            )
        except TypeError, ValueError:
            safe_content = False
        if (
            not isinstance(artifact, dict)
            or set(artifact) != {"artifact_id", "source_sha256", "content"}
            or not isinstance(artifact.get("artifact_id"), str)
            or re.fullmatch(
                r"step-[0-9]{2}-evidence-[0-9]{2}",
                artifact["artifact_id"],
            )
            is None
            or not isinstance(artifact.get("source_sha256"), str)
            or re.fullmatch(r"[a-f0-9]{64}", artifact["source_sha256"]) is None
            or not isinstance(artifact.get("content"), dict)
            or not safe_content
            or artifact["content"].get("kind")
            not in {
                "gatt_trace_metadata",
                "gatt_events",
                "gatt_frames",
                "scenario_checkpoint",
                "guided_step_evidence",
            }
        ):
            raise HAAPIError("Invalid public guided artifact entry")
        artifact_ids.append(artifact["artifact_id"])
    if len(artifact_ids) != len(set(artifact_ids)):
        raise HAAPIError("Duplicate public guided artifact reference")


def _validate_bronze_trace_and_freshness(
    value: dict[str, Any], data: dict[str, bytes], captures: dict[str, Any]
) -> None:
    if value.get("protocol_probe") == "verified":
        decoded_event = None
        try:
            public_events = [
                _load_public_json(line) for line in data["events.jsonl"].splitlines()
            ]
            public_frames = [
                _load_public_json(line) for line in data["frames.jsonl"].splitlines()
            ]
        except (KeyError, UnicodeError, ValueError) as exc:
            raise HAAPIError("Bronze protocol references have no trace") from exc
        capture_id = value["protocol_capture_id"]
        status_seq = value["protocol_status_request_seq"]
        write_ok_seq = value["protocol_status_write_ok_seq"]
        decoded_seq = value["protocol_decoded_response_seq"]
        status_event = next(
            (
                row
                for row in public_events
                if row.get("capture_id") == capture_id and row.get("seq") == status_seq
            ),
            None,
        )
        decoded_event = next(
            (
                row
                for row in public_events
                if row.get("capture_id") == capture_id and row.get("seq") == decoded_seq
            ),
            None,
        )
        write_ok_event = next(
            (
                row
                for row in public_events
                if row.get("capture_id") == capture_id
                and row.get("seq") == write_ok_seq
            ),
            None,
        )
        capture_started_events = [
            row
            for row in public_events
            if row.get("capture_id") == capture_id
            and row.get("event") == "capture_started"
        ]
        capture_stopped_events = [
            row
            for row in public_events
            if row.get("capture_id") == capture_id
            and row.get("event") == "capture_stopped"
        ]
        status_frame = next(
            (
                row
                for row in public_frames
                if row.get("capture_id") == capture_id and row.get("seq") == status_seq
            ),
            None,
        )
        capture = next(
            (
                row
                for row in captures.get("by_capture", [])
                if row.get("capture_id") == capture_id
            ),
            None,
        )
        if not (
            isinstance(status_event, dict)
            and status_event.get("event") == "write_attempt"
            and isinstance(write_ok_event, dict)
            and write_ok_event.get("event") == "write_ok"
            and status_seq < write_ok_seq
            and status_seq < decoded_seq
            and isinstance(decoded_event, dict)
            and decoded_event.get("event") == "status_data_decoded"
            and status_event.get("session_generation")
            == decoded_event.get("session_generation")
            and write_ok_event.get("session_generation")
            == status_event.get("session_generation")
            and isinstance(status_frame, dict)
            and status_frame.get("direction") == "tx"
            and status_frame.get("command_type") == "status_request"
            and status_frame.get("frame_validation") == "validated_tx"
            and isinstance(capture, dict)
            and capture.get("route") == value.get("protocol_route")
            and capture.get("complete") is True
        ):
            raise HAAPIError("Bronze protocol evidence is not capture-bound")
        freshness = value.get("status_freshness")
        if freshness is not None and (
            len(capture_started_events) != 1
            or len(capture_stopped_events) != 1
            or freshness.get("capture_id") != capture_id
            or freshness.get("session_generation")
            != decoded_event.get("session_generation")
            or freshness.get("decoded_response_seq") != decoded_seq
            or freshness.get("decoded_response_at_utc") != decoded_event.get("utc")
            or freshness.get("status_measurement")
            != decoded_event.get("status_measurement")
            or freshness.get("capture_started_seq")
            != capture_started_events[0].get("seq")
            or freshness.get("capture_stopped_seq")
            != capture_stopped_events[0].get("seq")
            or capture_started_events[0].get("session_generation")
            != decoded_event.get("session_generation")
        ):
            raise HAAPIError("Bronze status freshness is not capture-bound")
        samples_fresh = _bronze_samples_fresh(
            value["samples"],
            status_evidence=freshness,
            status_event=decoded_event,
            allow_missing_source=True,
        )
    else:
        if value.get("status_freshness") is not None:
            raise HAAPIError("Bronze status freshness has no verified protocol trace")
        samples_fresh = _bronze_samples_fresh(
            value["samples"], allow_missing_source=True
        )
    if value["fresh_verified_samples"] != samples_fresh:
        raise HAAPIError("Bronze freshness claim does not match its evidence")


def _validate_bronze_member(
    value: dict[str, Any], data: dict[str, bytes], captures: dict[str, Any]
) -> None:
    if (
        set(value)
        != {
            "schema_version",
            "sample_sha256",
            "samples",
            "fresh_verified_samples",
            "status_freshness",
            "physical_observation",
            "protocol_probe",
            "protocol_trace_sha256",
            "protocol_status_request_hex",
            "protocol_route",
            "protocol_session_generation",
            "protocol_status_request_seq",
            "protocol_status_write_ok_seq",
            "protocol_decoded_response_seq",
            "protocol_capture_id",
            "protocol_evidence",
            "qualification_status",
        }
        or not isinstance(value.get("sample_sha256"), list)
        or len(value["sample_sha256"]) != 2
        or any(
            not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None
            for digest in value["sample_sha256"]
        )
        or type(value.get("fresh_verified_samples")) is not bool
        or not isinstance(value.get("samples"), list)
        or len(value["samples"]) not in {0, 2}
        or any(
            not isinstance(sample, dict)
            or set(sample) != {"sampled_at_utc", "telemetry"}
            or _safe_utc(sample.get("sampled_at_utc")) != sample.get("sampled_at_utc")
            or not isinstance(sample.get("telemetry"), dict)
            or set(sample["telemetry"]) - set(SENSOR_KEYS + BINARY_KEYS)
            or any(
                not isinstance(record, dict)
                or set(record) - {"value", "verified", "sample_age_seconds"}
                or type(record.get("verified")) is not bool
                or not _is_public_read_only_value(key, record.get("value"))
                or record["verified"] != (record["value"] is not None)
                or (
                    "sample_age_seconds" in record
                    and (
                        type(record["sample_age_seconds"]) is not int
                        or not 0 <= record["sample_age_seconds"] <= 86_400
                        or not record["verified"]
                    )
                )
                for key, record in sample["telemetry"].items()
            )
            for sample in value["samples"]
        )
        or value.get("status_freshness") is not None
        and (
            not isinstance(value["status_freshness"], dict)
            or set(value["status_freshness"])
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
            or not isinstance(value["status_freshness"].get("capture_id"), str)
            or re.fullmatch(
                r"capture-[0-9]{4}",
                value["status_freshness"]["capture_id"],
            )
            is None
            or type(value["status_freshness"].get("session_generation")) is not int
            or not 1 <= value["status_freshness"]["session_generation"] <= 1_000_000
            or type(value["status_freshness"].get("status_notification_count_before"))
            is not int
            or type(value["status_freshness"].get("status_notification_count_after"))
            is not int
            or not 0
            <= value["status_freshness"]["status_notification_count_before"]
            < value["status_freshness"]["status_notification_count_after"]
            <= 1_000_000_000
            or type(value["status_freshness"].get("decoded_response_seq")) is not int
            or value["status_freshness"]["decoded_response_seq"] < 1
            or type(value["status_freshness"].get("capture_started_seq")) is not int
            or type(value["status_freshness"].get("capture_stopped_seq")) is not int
            or not value["status_freshness"]["capture_started_seq"]
            < value["status_freshness"]["decoded_response_seq"]
            < value["status_freshness"]["capture_stopped_seq"]
            or _safe_utc(value["status_freshness"].get("decoded_response_at_utc"))
            != value["status_freshness"].get("decoded_response_at_utc")
            or not _valid_status_measurement(
                value["status_freshness"].get("status_measurement")
            )
        )
        or value.get("physical_observation")
        not in {"plausible", "implausible", "unable_to_observe"}
        or value.get("protocol_probe")
        not in {"not_observed", "inconclusive", "verified"}
        or value.get("qualification_status") != "inconclusive"
        or (
            value.get("protocol_probe") == "verified"
            and (
                not isinstance(value.get("protocol_trace_sha256"), str)
                or re.fullmatch(r"[a-f0-9]{64}", value["protocol_trace_sha256"]) is None
                or value.get("protocol_route") not in {"local_adapter", "active_proxy"}
                or value.get("protocol_status_request_hex") != BRONZE_STATUS_REQUEST
                or type(value.get("protocol_session_generation")) is not int
                or type(value.get("protocol_status_request_seq")) is not int
                or type(value.get("protocol_status_write_ok_seq")) is not int
                or type(value.get("protocol_decoded_response_seq")) is not int
                or value["protocol_status_write_ok_seq"]
                <= value["protocol_status_request_seq"]
                or value["protocol_decoded_response_seq"]
                <= value["protocol_status_request_seq"]
                or not isinstance(value.get("protocol_capture_id"), str)
                or re.fullmatch(r"capture-[0-9]{4}", value["protocol_capture_id"])
                is None
                or value.get("protocol_evidence")
                != [
                    f"{value['protocol_capture_id']}:{value['protocol_status_request_seq']}",
                    f"{value['protocol_capture_id']}:{value['protocol_status_write_ok_seq']}",
                    f"{value['protocol_capture_id']}:{value['protocol_decoded_response_seq']}",
                ]
            )
        )
        or (
            value.get("protocol_probe") != "verified"
            and any(
                value.get(key) is not None
                for key in (
                    "protocol_trace_sha256",
                    "protocol_status_request_hex",
                    "protocol_route",
                    "protocol_session_generation",
                    "protocol_status_request_seq",
                    "protocol_status_write_ok_seq",
                    "protocol_decoded_response_seq",
                    "protocol_capture_id",
                )
            )
        )
        or (
            value.get("protocol_probe") != "verified"
            and value.get("protocol_evidence") != []
        )
    ):
        raise HAAPIError("Invalid public Bronze evidence")
    _validate_bronze_trace_and_freshness(value, data, captures)
