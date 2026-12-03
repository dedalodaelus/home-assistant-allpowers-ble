from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from scripts.hil._qualification.provenance import _capture_rows
from scripts.hil._qualification.schema import STATUS_REQUEST


def _has_bound_bronze_probe(
    values: Any,
    *,
    route: Any,
    revision_id: str,
    firmware_version: Any,
    run_id: Any,
    captured_at: Any,
    session_id: Any,
    build_fingerprint: Any,
    repo_root: Path | None = None,
) -> bool:
    """Require a scoped status write, successful GATT completion, and response."""
    rows = _capture_rows(values, repo_root=repo_root)
    if rows is None:
        return False
    scope = {
        "route": route,
        "revision_id": revision_id,
        "firmware_version": firmware_version,
        "run_id": run_id,
        "captured_at": captured_at,
        "session_id": session_id,
        "build_fingerprint": build_fingerprint,
    }
    requests = [
        row
        for row in rows
        if all(row.get(key) == value for key, value in scope.items())
        and row.get("event") == "write_attempt"
        and row.get("direction") == "write"
        and isinstance(row.get("frame_hex"), str)
        and row["frame_hex"].lower() == STATUS_REQUEST.hex()
        and row.get("verdict") == "ok"
        and isinstance(row.get("capture_id"), str)
        and type(row.get("session_generation")) is int
        and type(row.get("seq")) is int
    ]
    for request in requests:
        write_ok = next(
            (
                row
                for row in rows
                if all(row.get(key) == value for key, value in scope.items())
                and row.get("capture_id") == request["capture_id"]
                and row.get("session_generation") == request["session_generation"]
                and type(row.get("seq")) is int
                and row["seq"] > request["seq"]
                and row.get("event") == "write_ok"
                and row.get("direction") == "write"
                and row.get("verdict") == "ok"
            ),
            None,
        )
        if write_ok is None:
            continue
        if any(
            all(row.get(key) == value for key, value in scope.items())
            and row.get("capture_id") == request["capture_id"]
            and row.get("session_generation") == request["session_generation"]
            and row.get("seq", 0) > request["seq"]
            and row.get("event") == "status_data_decoded"
            and row.get("direction") == "notify"
            and row.get("verdict") == "ok"
            for row in rows
        ):
            return True
    return False


def _capture_bound_fresh_telemetry(item: dict[str, Any], root: Path) -> bool:
    """Validate fallback freshness against imported public bytes and decoded event."""
    paths = item.get("evidence")
    if not isinstance(paths, list):
        return False
    bronze_path = next(
        (
            path
            for path in paths
            if isinstance(path, str) and Path(path).name == "tier-bronze-read-only.json"
        ),
        None,
    )
    events_path = next(
        (
            path
            for path in paths
            if isinstance(path, str) and Path(path).name == "events.jsonl"
        ),
        None,
    )
    if bronze_path is None or events_path is None:
        return False
    try:
        bronze = json.loads((root / bronze_path).read_text(encoding="utf-8"))
        if not isinstance(bronze, dict):
            return False
        freshness = bronze.get("status_freshness")
        if not isinstance(freshness, dict):
            return False
        events = [
            json.loads(line)
            for line in (root / events_path).read_text(encoding="utf-8").splitlines()
            if line
        ]
        if any(not isinstance(row, dict) for row in events):
            return False
        capture_id = bronze.get("protocol_capture_id")
        generation = bronze.get("protocol_session_generation")
        decoded_seq = bronze.get("protocol_decoded_response_seq")
        request_seq = bronze.get("protocol_status_request_seq")
        write_ok_seq = bronze.get("protocol_status_write_ok_seq")
        event = next(
            (
                row
                for row in events
                if isinstance(freshness, dict)
                and row.get("capture_id") == capture_id
                and row.get("seq") == freshness.get("decoded_response_seq")
            ),
            None,
        )
        started = [
            row
            for row in events
            if row.get("capture_id") == capture_id
            and row.get("event") == "capture_started"
        ]
        stopped = [
            row
            for row in events
            if row.get("capture_id") == capture_id
            and row.get("event") == "capture_stopped"
        ]
        stopped_generation = (
            stopped[0].get("session_generation") if len(stopped) == 1 else None
        )
        write_attempt = next(
            (
                row
                for row in events
                if row.get("capture_id") == capture_id
                and row.get("seq") == request_seq
                and row.get("event") == "write_attempt"
            ),
            None,
        )
        write_ok = next(
            (
                row
                for row in events
                if row.get("capture_id") == capture_id
                and row.get("seq") == write_ok_seq
                and row.get("event") == "write_ok"
            ),
            None,
        )
        from scripts.hil.evidence import _bronze_samples_fresh

        return bool(
            isinstance(bronze, dict)
            and bronze.get("protocol_probe") == "verified"
            and isinstance(capture_id, str)
            and type(generation) is int
            and type(decoded_seq) is int
            and type(request_seq) is int
            and type(write_ok_seq) is int
            and request_seq < write_ok_seq
            and request_seq < decoded_seq
            and freshness.get("capture_id") == capture_id
            and freshness.get("session_generation") == generation
            and freshness.get("decoded_response_seq") == decoded_seq
            and len(started) == len(stopped) == 1
            and started[0].get("session_generation") == generation
            and (
                stopped_generation is None
                or (
                    type(stopped_generation) is int and stopped_generation == generation
                )
            )
            and started[0].get("seq") == freshness.get("capture_started_seq")
            and stopped[0].get("seq") == freshness.get("capture_stopped_seq")
            and isinstance(write_attempt, dict)
            and write_attempt.get("session_generation") == generation
            and isinstance(write_ok, dict)
            and write_ok.get("session_generation") == generation
            and isinstance(event, dict)
            and event.get("event") == "status_data_decoded"
            and event.get("session_generation") == generation
            and event.get("utc") == freshness.get("decoded_response_at_utc")
            and event.get("status_measurement") == freshness.get("status_measurement")
            and isinstance(bronze.get("samples"), list)
            and _bronze_samples_fresh(
                bronze["samples"],
                status_evidence=freshness,
                status_event=event,
                allow_missing_source=True,
            )
        )
    except OSError, UnicodeError, ValueError, TypeError:
        return False
