"""Project validated private GATT traces into public event/frame rows."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ...api import HAAPIError
from ..contract_proofs import (
    _verified_transaction_references,
)
from .sources import _read_json, _read_jsonl
from ..schema.common import (
    EVENT_NAMES,
    PUBLIC_SCHEMA,
)
from ...trace import _validate_trace_result


def _project_private_traces(
    private: Path,
    raw_run_id: Any,
    missing_sources: list[str],
    scenario_source: dict[str, Any] | None,
) -> tuple[dict[str, bytes], list[str], list[dict[str, Any]], dict[str, Any]]:
    files: dict[str, bytes] = {}
    omissions = [
        "raw_frame_payloads",
        "private_identifiers",
        "unvalidated_trace_correlations",
    ]
    if missing_sources:
        omissions.append("missing_run_metadata")
    capture_index = 0
    capture_stats: list[dict[str, Any]] = []
    trace_references: dict[
        str,
        tuple[list[str], bool, dict[int, dict[str, Any]], dict[int, dict[str, Any]]],
    ] = {}
    transaction_kind_by_trace_seq: dict[tuple[str, int], str] = {}
    scenario_source = scenario_source or {}
    trace_root = private / "traces"
    trace_dirs = (
        sorted(p for p in trace_root.glob("*") if p.is_dir())
        if trace_root.exists()
        else []
    )
    if len(trace_dirs) > 128:
        raise HAAPIError("Too many private HIL trace captures")
    for base in [private, *trace_dirs]:
        event_path = base / "events.jsonl"
        if not event_path.exists():
            continue
        trace_path = base / "trace.json"
        if not trace_path.exists():
            omissions.append("trace_metadata_unavailable")
            continue
        trace_meta = _read_json(trace_path)
        trace_scenario = trace_meta.get("scenario_id")
        if (
            type(trace_meta.get("schema_version")) is not int
            or trace_meta.get("schema_version") not in {1, 2}
            or trace_meta.get("run_id") != raw_run_id
            or not isinstance(raw_run_id, str)
            or re.fullmatch(r"[a-f0-9]{16}", raw_run_id) is None
            or not isinstance(trace_scenario, str)
            or re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", trace_scenario) is None
        ):
            raise HAAPIError("HIL trace identity does not match its run")
        frames_path = base / "frames.jsonl"
        capture_id = trace_meta.get("capture_id")
        requested_route = trace_meta.get("requested_route")
        if not isinstance(capture_id, str) or not isinstance(requested_route, str):
            raise HAAPIError("HIL trace capture identity is incomplete")
        trace_result = {
            **trace_meta,
            "events": _read_jsonl(event_path),
            "frames": _read_jsonl(frames_path) if frames_path.exists() else [],
        }
        try:
            _validate_trace_result(
                trace_result,
                run_id=raw_run_id,
                scenario_id=trace_scenario,
                capture_id=capture_id,
                requested_route=requested_route,
                expected_version=trace_meta.get("schema_version"),
                expected_scope=trace_meta.get("capture_scope", "runtime_entry"),
            )
        except (HAAPIError, TypeError, ValueError, KeyError) as exc:
            raise HAAPIError("Private HIL trace validation failed") from exc
        source_events = trace_result["events"]
        source_by_seq = {item["seq"]: item for item in source_events}
        source_frames = trace_result["frames"]
        frames_by_seq = {item["seq"]: item for item in source_frames}
        trace_name = f"traces/{base.name}"
        for step in scenario_source.get("steps", []):
            if not isinstance(step, dict):
                continue
            for trace_key, transaction_key in (
                ("trace", "transaction"),
                ("cleanup_trace", "cleanup_transaction"),
            ):
                transaction = step.get(transaction_key)
                if step.get(trace_key) != trace_name or not isinstance(
                    transaction, dict
                ):
                    continue
                seqs = _verified_transaction_references(
                    transaction, source_by_seq, frames_by_seq
                )
                for seq in seqs:
                    transaction_kind_by_trace_seq[(trace_name, seq)] = transaction[
                        "kind"
                    ]
        total_rows = len(source_events)
        capture_rows = []
        for item in source_events:
            seq, event = item["seq"], item["event"]
            if event in EVENT_NAMES:
                capture_rows.append(
                    (
                        seq,
                        (
                            "status_data_decoded"
                            if event == "notification_decoded"
                            and isinstance(item.get("decoded_packet_types"), list)
                            and "StatusData" in item["decoded_packet_types"]
                            else event
                        ),
                        item["utc"],
                        item["elapsed_ms"],
                        item["session_generation"],
                        item["observed_route"],
                    )
                )
        if (
            type(trace_meta.get("event_count")) is not int
            or trace_meta["event_count"] != total_rows
        ):
            raise HAAPIError("Private HIL trace event count mismatch")
        if len(capture_rows) != total_rows:
            omissions.append("unknown_event_names_omitted")
        if capture_rows:
            capture_index += 1
            route = trace_meta.get("observed_route")
            if route not in {"local_adapter", "active_proxy", "unverified", "mixed"}:
                route = "unverified"
            frame_count = trace_meta.get("frame_count", 0)
            dropped_events = trace_meta.get("dropped_events", 0)
            dropped_frames = trace_meta.get("dropped_frames", 0)
            if any(
                type(value) is not int or not 0 <= value <= 1_000_000
                for value in (frame_count, dropped_events, dropped_frames)
            ):
                raise HAAPIError("Invalid private HIL trace counters")
            complete = (
                (
                    trace_meta.get("complete") is True
                    or trace_meta.get("capture_complete") is True
                )
                and dropped_events == 0
                and dropped_frames == 0
                and trace_meta.get("event_count") == total_rows
                and total_rows == len(capture_rows)
            )
            public_capture_id = f"capture-{capture_index:04d}"
            capture_stats.append(
                {
                    "capture_id": public_capture_id,
                    "events": len(capture_rows),
                    "frames": 0,
                    "dropped_events": dropped_events,
                    "dropped_frames": dropped_frames,
                    "complete": complete,
                    "route": route,
                }
            )
            if base != private:
                trace_references[f"traces/{base.name}"] = (
                    [f"{public_capture_id}:{seq}" for seq, *_ in capture_rows],
                    not complete,
                    {item["seq"]: item for item in source_events},
                    {item["seq"]: item for item in source_frames},
                )
            rows = []
            for (
                seq,
                event,
                item_utc,
                elapsed_ms,
                generation,
                event_route,
            ) in capture_rows:
                item = source_by_seq[seq]
                public_row = {
                    "schema_version": PUBLIC_SCHEMA,
                    "capture_id": public_capture_id,
                    "seq": seq,
                    "event": event,
                    "layer": "gatt_api",
                    "utc": item_utc,
                    "elapsed_ms": elapsed_ms,
                    "session_generation": generation,
                    "observed_route": event_route,
                    "transaction_kind": item.get("transaction_kind")
                    if item.get("transaction_kind") in {"output", "settings"}
                    else transaction_kind_by_trace_seq.get(
                        (f"traces/{base.name}", seq)
                    ),
                }
                measurement = item.get("status_measurement")
                if event == "status_data_decoded" and isinstance(measurement, dict):
                    public_row["status_measurement"] = dict(measurement)
                rows.append(public_row)
            existing = files.get("events.jsonl", b"")
            files["events.jsonl"] = existing + b"".join(
                (json.dumps(row, sort_keys=True) + "\n").encode() for row in rows
            )
            public_frames = []
            for frame in trace_result["frames"]:
                if frame.get("event") not in EVENT_NAMES:
                    continue
                public_frames.append(
                    {
                        "schema_version": PUBLIC_SCHEMA,
                        "capture_id": public_capture_id,
                        "seq": frame["seq"],
                        "direction": frame["direction"],
                        "command_type": frame["command_type"],
                        "frame_validation": frame["frame_validation"],
                        "session_generation": frame["session_generation"],
                        "payload_omitted": True,
                    }
                )
            capture_stats[-1]["frames"] = len(public_frames)
            existing_frames = files.get("frames.jsonl", b"")
            files["frames.jsonl"] = existing_frames + b"".join(
                (json.dumps(row, sort_keys=True) + "\n").encode()
                for row in public_frames
            )
    return files, omissions, capture_stats, trace_references
