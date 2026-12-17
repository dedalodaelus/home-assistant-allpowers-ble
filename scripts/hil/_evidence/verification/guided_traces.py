"""Check nested guided trace consistency using only public evidence."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from ...api import HAAPIError

_RowsBySeq = dict[int, dict[str, Any]]
_TraceRows = tuple[_RowsBySeq, _RowsBySeq]


def _ordered_rows(rows: list[dict[str, Any]]) -> _RowsBySeq:
    by_seq = {}
    previous = 0
    for row in rows:
        seq = row["seq"]
        if seq <= previous:
            raise HAAPIError(
                "Public guided trace row sequences are not strictly increasing"
            )
        by_seq[seq] = row
        previous = seq
    return by_seq


def _validate_v2_routes(trace: dict[str, Any], events: list[dict[str, Any]]) -> None:
    route = trace["observed_route"]
    observations = {}
    for row in events:
        row_route = row["observed_route"]
        if route in {"local_adapter", "active_proxy"} and row_route not in {
            route,
            "unverified",
        }:
            raise HAAPIError(
                "Public guided trace route contradicts its route observations"
            )
        if row["event"] == "route_observed":
            generation = row.get("session_generation")
            if generation is None or generation in observations:
                raise HAAPIError(
                    "Invalid public guided trace route observation generation"
                )
            observations[generation] = row

    # A missing observation may still account for a surviving row's route.
    if trace["dropped_events"]:
        return
    routes = {row["observed_route"] for row in observations.values()}
    if not routes or "unverified" in routes:
        summary = "unverified"
    elif len(routes) == 1:
        summary = next(iter(routes))
    else:
        summary = "mixed"
    if route != summary:
        raise HAAPIError("Public guided trace route contradicts its route observations")
    for row in events:
        observation = observations.get(row.get("session_generation"))
        expected = (
            observation["observed_route"]
            if observation is not None and row["seq"] >= observation["seq"]
            else "unverified"
        )
        if row["observed_route"] != expected:
            raise HAAPIError(
                "Public guided trace row route contradicts observation timing"
            )


def _validate_frame_events(
    frames: list[dict[str, Any]], events: _RowsBySeq, dropped_events: int
) -> None:
    for frame in frames:
        event = events.get(frame["seq"])
        if event is None:
            if not dropped_events:
                raise HAAPIError("Public guided trace frame has no corresponding event")
        elif any(
            frame.get(key) != event.get(key)
            for key in ("event", "session_generation", "transaction_sha256")
        ):
            raise HAAPIError(
                "Public guided trace frame contradicts its corresponding event"
            )


def _validate_trace(
    trace: dict[str, Any],
    siblings: dict[tuple[str, str], list[dict[str, Any]]],
) -> _TraceRows | None:
    if trace["complete"] and (trace["dropped_events"] or trace["dropped_frames"]):
        raise HAAPIError("Complete public guided trace reports dropped rows")
    events = trace.get("events", [])
    if trace["schema_version"] == 1 and (
        trace["observed_route"] != "unverified"
        or any(row["observed_route"] != "unverified" for row in events)
    ):
        raise HAAPIError("Public guided v1 trace contains a concrete route claim")
    if "events" not in trace:
        return None

    frames = trace["frames"]
    # The exporter can omit rows whose event names are outside the public schema.
    if len(events) > trace["event_count"] or len(frames) > trace["frame_count"]:
        raise HAAPIError("Public guided trace rows exceed the declared counters")
    events_by_seq = _ordered_rows(events)
    frames_by_seq = _ordered_rows(frames)
    if trace["schema_version"] == 2:
        _validate_v2_routes(trace, events)
    _validate_frame_events(frames, events_by_seq, trace["dropped_events"])
    for channel in ("events", "frames"):
        if (
            siblings.get((f"gatt_{channel}", trace[f"{channel}_sha256"]))
            != trace[channel]
        ):
            raise HAAPIError(
                "Public guided trace rows disagree with same-step sibling evidence"
            )
    return events_by_seq, frames_by_seq


def _transaction_matches(transaction: dict[str, Any], rows: _TraceRows) -> bool:
    events, frames = rows
    write = events.get(transaction["write_seq"], {})
    submitted = events.get(transaction["submitted_seq"], {})
    confirmed = events.get(transaction["confirmed_seq"], {})
    frame = frames.get(transaction["write_seq"], {})
    kind = transaction["kind"]
    command = "output_control" if kind == "output" else "settings_control"
    return (
        write.get("event") == "write_attempt"
        and submitted.get("event") == "transaction_submitted"
        and submitted.get("transaction_kind") == kind
        and confirmed.get("event") == "transaction_confirmed"
        and confirmed.get("transaction_reason") == "matching_validated_telemetry"
        and frame.get("event") == "write_attempt"
        and frame.get("direction") == "tx"
        and frame.get("frame_validation") == "validated_tx"
        and frame.get("command_type") == command
        and all(
            row.get("transaction_sha256") == transaction["transaction_sha256"]
            and row.get("session_generation") == transaction["session_generation"]
            for row in (write, submitted, confirmed, frame)
        )
    )


def _validate_action(
    action: dict[str, Any],
    step_digests: set[str],
    traces: dict[str, list[tuple[dict[str, Any], _TraceRows | None]]],
) -> None:
    digests = set(action.get("trace_evidence_sha256") or ())
    if not digests <= step_digests:
        raise HAAPIError("Public guided action references evidence outside its step")
    cited_traces = [trace for digest in digests for trace in traces.get(digest, [])]
    if len(cited_traces) == 1:
        metadata, _ = cited_traces[0]
        if (
            action.get("trace_valid", True) is not True
            or action.get("trace_route", metadata["observed_route"])
            != metadata["observed_route"]
            or action.get("trace_complete", metadata["complete"])
            != metadata["complete"]
        ):
            raise HAAPIError("Public guided action contradicts its trace metadata")
    transaction = action.get("transaction") or {}
    bundled_rows = [rows for _, rows in cited_traces if rows is not None]
    if (
        "write_seq" in transaction
        and bundled_rows
        and not any(_transaction_matches(transaction, rows) for rows in bundled_rows)
    ):
        raise HAAPIError("Public guided transaction disagrees with its trace rows")


def validate_guided_traces(
    execution: dict[str, Any], artifacts: dict[str, dict[str, Any]]
) -> None:
    """Check trace rows, sibling channels and cited actions within each step."""
    for step in execution["steps"]:
        entries = [artifacts[ref["artifact_id"]] for ref in step["machine_evidence"]]
        step_digests = {entry["source_sha256"] for entry in entries}
        siblings: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for entry in entries:
            content = entry["content"]
            kind = content["kind"]
            if kind in {"gatt_events", "gatt_frames"}:
                key = kind, entry["source_sha256"]
                if siblings.setdefault(key, content["rows"]) != content["rows"]:
                    raise HAAPIError(
                        "Public guided sibling evidence disagrees for the same digest"
                    )

        traces: dict[str, list[tuple[dict[str, Any], _TraceRows | None]]] = defaultdict(
            list
        )
        for entry in entries:
            content = entry["content"]
            if content["kind"] == "gatt_trace_metadata":
                rows = _validate_trace(content, siblings)
                traces[entry["source_sha256"]].append((content, rows))

        for entry in entries:
            content = entry["content"]
            if content["kind"] == "guided_step_evidence":
                for action in content["actions"]:
                    _validate_action(action, step_digests, traces)
