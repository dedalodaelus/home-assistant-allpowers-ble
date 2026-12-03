"""Bind Bronze-specific read-only proof references to capture identities."""

from __future__ import annotations

import json
from typing import Any

from ..schema.common import _load_public_json


def _bind_bronze_protocol_evidence(
    files: dict[str, bytes], trace_references: dict[str, Any]
) -> bytes | None:
    if "tier-bronze-read-only.json" in files:
        bronze_public = _load_public_json(files["tier-bronze-read-only.json"])
        if bronze_public.get("protocol_probe") == "verified":
            protocol_trace = trace_references.get("traces/bronze_read_only")
            if protocol_trace is not None:
                all_refs, capture_incomplete, source_events, source_frames = (
                    protocol_trace
                )
                capture_id = all_refs[0].split(":", 1)[0] if all_refs else None
                status_seq = bronze_public["protocol_status_request_seq"]
                write_ok_seq = bronze_public["protocol_status_write_ok_seq"]
                decoded_seq = bronze_public["protocol_decoded_response_seq"]
                status_event = source_events.get(status_seq)
                write_ok_event = source_events.get(write_ok_seq)
                status_frame = source_frames.get(status_seq)
                decoded_event = source_events.get(decoded_seq)
                if (
                    not capture_incomplete
                    and capture_id is not None
                    and isinstance(status_event, dict)
                    and status_event.get("event") == "write_attempt"
                    and isinstance(write_ok_event, dict)
                    and write_ok_event.get("event") == "write_ok"
                    and status_seq < write_ok_seq
                    and status_seq < decoded_seq
                    and isinstance(status_frame, dict)
                    and status_frame.get("direction") == "tx"
                    and status_frame.get("command_type") == "status_request"
                    and status_frame.get("frame_validation") == "validated_tx"
                    and isinstance(decoded_event, dict)
                    and decoded_event.get("event") == "notification_decoded"
                    and isinstance(decoded_event.get("decoded_packet_types"), list)
                    and "StatusData" in decoded_event["decoded_packet_types"]
                    and decoded_event.get("session_generation")
                    == status_event.get("session_generation")
                    and write_ok_event.get("session_generation")
                    == status_event.get("session_generation")
                ):
                    bronze_public["protocol_capture_id"] = capture_id
                    if isinstance(bronze_public.get("status_freshness"), dict):
                        bronze_public["status_freshness"]["capture_id"] = capture_id
                    bronze_public["protocol_evidence"] = [
                        f"{capture_id}:{status_seq}",
                        f"{capture_id}:{write_ok_seq}",
                        f"{capture_id}:{decoded_seq}",
                    ]
                else:
                    bronze_public["protocol_probe"] = "inconclusive"
                    bronze_public["status_freshness"] = None
                    for key in (
                        "protocol_trace_sha256",
                        "protocol_status_request_hex",
                        "protocol_route",
                        "protocol_session_generation",
                        "protocol_status_request_seq",
                        "protocol_status_write_ok_seq",
                        "protocol_decoded_response_seq",
                    ):
                        bronze_public[key] = None
            else:
                bronze_public["protocol_probe"] = "inconclusive"
                bronze_public["status_freshness"] = None
        return (json.dumps(bronze_public, sort_keys=True, indent=2) + "\n").encode()
    return None
