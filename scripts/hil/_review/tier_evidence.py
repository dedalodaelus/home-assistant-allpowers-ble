"""Extracted evidence review logic."""

from __future__ import annotations

from . import core as _core


def _validate_tier_review_header(
    value: dict[str, _core.Any], run: dict[str, _core.Any], tier: str
) -> tuple[str, _core.datetime]:
    expected = {
        "schema_version",
        "tier",
        "archive_sha256",
        "run_id",
        "reviewed_by",
        "reviewed_at",
        "reviewer_independent_from_operator",
        "transitions",
        "scenarios",
    }
    version = value.get("schema_version")
    assurance = value.get("assurance")
    if assurance is None:
        assurance = (
            "independently_reviewed"
            if value.get("reviewer_independent_from_operator") is True
            else "unknown"
        )
    if assurance not in {"operator_attested", "independently_reviewed", "unknown"}:
        raise _core.HAAPIError("Tier review assurance is invalid")
    accepted_keys = (
        {frozenset(expected), frozenset(expected | {"absences"})}
        if version == 1
        else {
            frozenset(expected | {"assurance"}),
            frozenset(expected | {"assurance", "absences"}),
            frozenset(expected | {"assurance", "absences", "exclusions"}),
        }
    )
    if (
        frozenset(value) not in accepted_keys
        or type(value.get("schema_version")) is not int
        or version not in {1, 2, 3}
        or value.get("tier") != tier
        or value.get("archive_sha256") != run.get("archive_sha256")
        or value.get("run_id") != run.get("run_id")
        or not isinstance(value.get("reviewed_by"), str)
        or _core.re.fullmatch(r"[A-Za-z0-9_. -]{1,80}", value["reviewed_by"].strip())
        is None
        or not isinstance(value.get("reviewed_at"), str)
        or type(value.get("reviewer_independent_from_operator")) is not bool
        or value.get("reviewer_independent_from_operator")
        is not (assurance == "independently_reviewed")
        or not isinstance(value.get("transitions"), list)
        or len(value["transitions"]) > 32
        or not isinstance(value.get("scenarios"), list)
        or len(value["scenarios"]) > 8
        or not isinstance(value.get("absences", []), list)
        or len(value.get("absences", [])) > 7
        or not isinstance(value.get("exclusions", []), list)
        or len(value.get("exclusions", [])) > 7
    ):
        raise _core.HAAPIError("Tier review file does not match this imported run")
    try:
        reviewed_at = _core.datetime.fromisoformat(
            value["reviewed_at"].replace("Z", "+00:00")
        )
        captured_at = _core.datetime.fromisoformat(
            run["captured_at"].replace("Z", "+00:00")
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise _core.HAAPIError("Tier review timestamp is invalid") from exc
    if (
        reviewed_at.tzinfo is None
        or captured_at.tzinfo is None
        or reviewed_at.astimezone(_core.UTC) < captured_at.astimezone(_core.UTC)
        or reviewed_at.astimezone(_core.UTC) > _core.datetime.now(_core.UTC)
    ):
        raise _core.HAAPIError(
            "Tier review timestamp must be timezone-aware and current"
        )
    return assurance, reviewed_at


def _tier_review_file(
    path: _core.Path, run: dict[str, _core.Any], tier: str
) -> tuple[
    str,
    str,
    str,
    list[dict[str, _core.Any]],
    list[dict[str, _core.Any]],
    list[dict[str, _core.Any]],
    list[dict[str, _core.Any]],
]:
    """Validate the exact run-bound local audit created by the tier wizard."""
    value = _core._json(path)
    assurance, reviewed_at = _validate_tier_review_header(value, run, tier)
    transition_keys = {
        "step_id",
        "initial_state",
        "target_state",
        "change_frame_evidence",
        "restore_frame_evidence",
        "change_trace_sha256",
        "restore_trace_sha256",
        "final_restore_frame_evidence",
        "final_restore_trace_sha256",
        "final_restore_state",
        "final_restoration_confirmed",
        "physical_change_confirmed",
        "physical_restoration_confirmed",
        "production_authorization_confirmed",
    }
    reference_keys = {
        "trace_sha256",
        "frame_sha256",
        "frame_seq",
        "transaction_sha256",
        "session_generation",
        "source_action_index",
        "action_stage",
        "source_step_id",
        "requested_state",
    }
    for item in value["transitions"]:
        step_name = item.get("step_id") if isinstance(item, dict) else None
        feature = (
            _core._TIER_STEP_FEATURES.get(step_name)
            if isinstance(step_name, str)
            else None
        )
        output_feature = feature in {"ac_output", "dc_output", "light_output"}
        initial_state = item.get("initial_state") if isinstance(item, dict) else None
        target_state = item.get("target_state") if isinstance(item, dict) else None
        final_restore_state = (
            item.get("final_restore_state") if isinstance(item, dict) else None
        )
        valid_final_state = (
            isinstance(final_restore_state, str)
            and final_restore_state in {"on", "off"}
            if output_feature
            else (
                type(final_restore_state) is bool
                if feature in {"eco_mode", "car_charger"}
                else (
                    type(final_restore_state) is int
                    and final_restore_state in {0, 1, 2}
                    if feature == "work_mode"
                    else (
                        type(final_restore_state) is int
                        and final_restore_state in {1, 2, 4, 6}
                        if feature == "eco_timeout"
                        else False
                    )
                )
            )
        )
        allowed_states = (
            isinstance(initial_state, str)
            and initial_state in {"on", "off"}
            and isinstance(target_state, str)
            and target_state in {"on", "off"}
            if output_feature
            else (
                type(initial_state) is bool and type(target_state) is bool
                if feature in {"eco_mode", "car_charger"}
                else (
                    type(initial_state) is int
                    and initial_state in {0, 1, 2}
                    and type(target_state) is int
                    and target_state in {0, 1, 2}
                    if feature == "work_mode"
                    else (
                        type(initial_state) is int
                        and initial_state in {1, 2, 4, 6}
                        and type(target_state) is int
                        and target_state in {1, 2, 4, 6}
                        if feature == "eco_timeout"
                        else False
                    )
                )
            )
        )
        if (
            not isinstance(item, dict)
            or set(item) != transition_keys
            or item.get("step_id") not in _core._TIER_STEP_FEATURES
            or not isinstance(item.get("change_frame_evidence"), dict)
            or not isinstance(item.get("restore_frame_evidence"), dict)
            or not isinstance(item.get("final_restore_frame_evidence"), dict)
            or not allowed_states
            or not valid_final_state
            or initial_state == target_state
            or any(
                set(item[key]) != reference_keys
                for key in (
                    "change_frame_evidence",
                    "restore_frame_evidence",
                    "final_restore_frame_evidence",
                )
            )
            or not isinstance(item.get("change_trace_sha256"), list)
            or not isinstance(item.get("restore_trace_sha256"), list)
            or not isinstance(item.get("final_restore_trace_sha256"), list)
            or any(
                not isinstance(digest, str)
                or _core.re.fullmatch(r"[a-f0-9]{64}", digest) is None
                for digest in (
                    item["change_trace_sha256"]
                    + item["restore_trace_sha256"]
                    + item["final_restore_trace_sha256"]
                )
            )
            or any(
                type(item.get(key)) is not bool
                for key in (
                    "physical_change_confirmed",
                    "physical_restoration_confirmed",
                    "final_restoration_confirmed",
                    "production_authorization_confirmed",
                )
            )
        ):
            raise _core.HAAPIError("Tier review transition is malformed")
        for index, name in enumerate(
            (
                "change_frame_evidence",
                "restore_frame_evidence",
                "final_restore_frame_evidence",
            )
        ):
            reference = item[name]
            expected_state = (
                target_state
                if index == 0
                else initial_state
                if index == 1
                else final_restore_state
            )
            expected_machine_state = (
                expected_state == "on" if output_feature else expected_state
            )
            if (
                any(
                    not isinstance(reference.get(key), str)
                    or _core.re.fullmatch(r"[a-f0-9]{64}", reference[key]) is None
                    for key in ("trace_sha256", "frame_sha256")
                )
                or type(reference.get("frame_seq")) is not int
                or reference["frame_seq"] < 1
                or type(reference.get("session_generation")) is not int
                or reference["session_generation"] < 1
                or type(reference.get("source_action_index")) is not int
                or reference.get("source_action_index")
                not in (
                    ({0, 1, 2, 3} if index < 2 else {3})
                    if output_feature
                    else {index if index < 2 else 1}
                )
                or reference.get("action_stage")
                != ("transition" if index == 0 else "restoration")
                or reference.get("source_step_id") != item["step_id"]
                or type(reference.get("requested_state"))
                is not type(expected_machine_state)
                or reference.get("requested_state") != expected_machine_state
                or reference["trace_sha256"]
                not in item[
                    "change_trace_sha256"
                    if index == 0
                    else "final_restore_trace_sha256"
                    if index == 2
                    else "restore_trace_sha256"
                ]
            ):
                raise _core.HAAPIError("Tier review frame reference is invalid")
        if (
            item["change_frame_evidence"]["session_generation"]
            != item["restore_frame_evidence"]["session_generation"]
        ):
            raise _core.HAAPIError(
                "Tier review actions cross a GATT session generation"
            )
        final_reference = item["final_restore_frame_evidence"]
        if final_reference["session_generation"] != item["change_frame_evidence"][
            "session_generation"
        ] or (not output_feature and final_reference != item["restore_frame_evidence"]):
            raise _core.HAAPIError("Tier review final restoration reference is invalid")
    scenario_keys = {
        "scenario",
        "source_step_id",
        "trace_sha256",
        "frame_sha256",
        "transaction_sha256",
        "frame_seq",
        "session_generation",
        "physical_action_confirmed",
        "physical_recovery_confirmed",
    }
    for item in value["scenarios"]:
        if (
            not isinstance(item, dict)
            or set(item) != scenario_keys
            or item.get("scenario") != "reconnect_failover"
            or item.get("source_step_id") != "basic_reconnect"
            or any(
                not isinstance(item.get(key), str)
                or _core.re.fullmatch(r"[a-f0-9]{64}", item[key]) is None
                for key in (
                    "trace_sha256",
                    "frame_sha256",
                    "transaction_sha256",
                )
            )
            or type(item.get("frame_seq")) is not int
            or item["frame_seq"] < 1
            or type(item.get("session_generation")) is not int
            or item["session_generation"] < 1
            or type(item.get("physical_action_confirmed")) is not bool
            or type(item.get("physical_recovery_confirmed")) is not bool
        ):
            raise _core.HAAPIError("Tier review scenario is malformed")
    absence_keys = {
        "feature",
        "source_step_id",
        "physical_absence_confirmed",
        "safe_disable_confirmed",
    }
    for item in value.get("absences", []):
        if (
            not isinstance(item, dict)
            or set(item) != absence_keys
            or item.get("feature") not in {"ac_output", "dc_output", "light_output"}
            or item.get("source_step_id")
            not in {"ac_output_cycle", "dc_output_cycle", "light_output_cycle"}
            or type(item.get("physical_absence_confirmed")) is not bool
            or type(item.get("safe_disable_confirmed")) is not bool
        ):
            raise _core.HAAPIError("Tier review absence decision is malformed")
    exclusion_keys = {"feature", "source_step_id", "scope_confirmed"}
    for item in value.get("exclusions", []):
        if (
            not isinstance(item, dict)
            or set(item) != exclusion_keys
            or item.get("feature") != "car_charger"
            or item.get("source_step_id") != "car_charger_reversal"
            or type(item.get("scope_confirmed")) is not bool
        ):
            raise _core.HAAPIError(
                "Tier review optional exclusion decision is malformed"
            )
    if len({item["scenario"] for item in value["scenarios"]}) != len(
        value["scenarios"]
    ):
        raise _core.HAAPIError("Tier review contains duplicate scenarios")
    return (
        value["reviewed_by"].strip(),
        reviewed_at.isoformat(),
        assurance,
        value["transitions"],
        value["scenarios"],
        value.get("absences", []),
        value.get("exclusions", []),
    )


def _reconnect_review_candidate(
    run: dict[str, _core.Any],
    execution_step: dict[str, _core.Any],
    artifact_rows: list[_core.Any],
) -> dict[str, _core.Any] | None:
    """Find a complete, same-route reconnect trace eligible for physical review."""
    if (
        execution_step.get("step_id") != "basic_reconnect"
        or execution_step.get("outcome") != "pass"
        or run.get("route") not in _core.validation.VERIFIED_ROUTES
        or run.get("capture_completeness") != "complete"
        or run.get("build_verification") != "verified"
    ):
        return None
    checkpoint_data = _reconnect_checkpoint_data(run, execution_step, artifact_rows)
    if checkpoint_data is None:
        return None
    generation, traces = checkpoint_data
    return next(
        (
            candidate
            for digest, trace in traces
            if (
                candidate := _verified_reconnect_trace_candidate(
                    run, digest, trace, generation
                )
            )
            is not None
        ),
        None,
    )


def _reconnect_checkpoint_data(
    run: dict[str, _core.Any],
    execution_step: dict[str, _core.Any],
    artifact_rows: list[_core.Any],
) -> tuple[int, list[tuple[str, dict[str, _core.Any]]]] | None:
    checkpoint, traces = _collect_reconnect_checkpoint(execution_step, artifact_rows)
    if checkpoint is None:
        return None
    rows = checkpoint.get("steps", [])
    actions = [
        row
        for row in rows
        if isinstance(row, dict) and row.get("step_id") == "operator_action"
    ]
    recoveries = [
        row
        for row in rows
        if isinstance(row, dict) and row.get("step_id") == "recovered_session"
    ]
    if len(actions) != 1 or not recoveries:
        return None
    action = actions[0]
    recovery = recoveries[-1]
    action_observation = action.get("observation", {})
    observation = recovery.get("observation", {})
    if isinstance(action_observation, dict) and isinstance(
        action_observation.get("observation"), dict
    ):
        action_observation = action_observation["observation"]
    if isinstance(observation, dict) and isinstance(
        observation.get("observation"), dict
    ):
        observation = observation["observation"]
    generation = observation.get("session_generation_after")
    if not _reconnect_checkpoint_supported(
        run, action, recovery, action_observation, observation, generation
    ):
        return None
    return generation, traces


def _collect_reconnect_checkpoint(
    execution_step: dict[str, _core.Any], artifact_rows: list[_core.Any]
) -> tuple[dict[str, _core.Any] | None, list[tuple[str, dict[str, _core.Any]]]]:
    by_id: dict[str, _core.Any] = {}
    by_source: dict[str, _core.Any] = {}
    for item in artifact_rows:
        if not isinstance(item, dict):
            continue
        artifact_id = item.get("artifact_id")
        source_digest = item.get("source_sha256")
        if isinstance(artifact_id, str):
            by_id[artifact_id] = item.get("content", {})
        if isinstance(source_digest, str):
            by_source[source_digest] = item.get("content", {})
    references = execution_step.get("machine_evidence", [])
    if not isinstance(references, list):
        return None, []
    checkpoint = None
    traces: list[tuple[str, dict[str, _core.Any]]] = []
    for reference in references:
        if not isinstance(reference, dict):
            continue
        artifact_id = reference.get("artifact_id")
        if not isinstance(artifact_id, str):
            continue
        content = by_id.get(artifact_id, {})
        if not isinstance(content, dict):
            continue
        if (
            content.get("kind") == "scenario_checkpoint"
            and content.get("scenario_id") == "recovery_reconnect"
        ):
            checkpoint = content
        elif content.get("kind") == "gatt_trace_metadata":
            digest = reference.get("source_sha256")
            if (
                isinstance(digest, str)
                and by_source.get(digest) is content
                and isinstance(content, dict)
            ):
                traces.append((digest, content))
    return checkpoint if isinstance(checkpoint, dict) else None, traces


def _reconnect_checkpoint_supported(
    run: dict[str, _core.Any],
    action: dict[str, _core.Any],
    recovery: dict[str, _core.Any],
    action_observation: dict[str, _core.Any],
    observation: dict[str, _core.Any],
    generation: _core.Any,
) -> bool:
    return (
        action.get("outcome") == "pass"
        and action_observation.get("operator_action")
        == "route interruption and restoration"
        and action_observation.get("operator_confirmed") is True
        and action_observation.get("disconnect_observed") is True
        and action_observation.get("observed_connected") is False
        and action_observation.get("restoration_confirmed") is True
        and recovery.get("outcome") == "pass"
        and observation.get("disconnect_observed") is True
        and observation.get("connected") is True
        and observation.get("status_fresh") is True
        and observation.get("fresh_status_telemetry") is True
        and observation.get("route_verified") is True
        and observation.get("trace_complete") is True
        and observation.get("physical_outcome") == "yes"
        and observation.get("route") == run.get("route")
        and type(observation.get("session_generation_before")) is int
        and type(generation) is int
        and generation != observation.get("session_generation_before")
    )


def _verified_reconnect_trace_candidate(
    run: dict[str, _core.Any],
    digest: str,
    trace: dict[str, _core.Any],
    generation: int,
) -> dict[str, _core.Any] | None:
    trace_events = trace.get("events")
    trace_frames = trace.get("frames")
    if (
        trace.get("complete") is not True
        or trace.get("dropped_events") != 0
        or trace.get("dropped_frames") != 0
        or trace.get("observed_route") != run.get("route")
        or not isinstance(trace_events, list)
        or not isinstance(trace_frames, list)
    ):
        return None
    decoded = any(
        isinstance(event, dict)
        and event.get("event") == "notification_decoded"
        and event.get("session_generation") == generation
        and event.get("observed_route") == run.get("route")
        and "StatusData" in event.get("decoded_packet_types", [])
        for event in trace_events
    )
    if not decoded:
        return None
    for frame in trace_frames:
        if not (
            isinstance(frame, dict)
            and frame.get("event") == "write_attempt"
            and frame.get("direction") == "tx"
            and frame.get("command_type") == "status_request"
            and frame.get("frame_validation") == "validated_tx"
            and frame.get("session_generation") == generation
            and frame.get("frame_sha256")
            == _core.hashlib.sha256(bytes.fromhex(_core.STATUS_REQUEST_HEX)).hexdigest()
            and isinstance(frame.get("transaction_sha256"), str)
            and _core.re.fullmatch(r"[a-f0-9]{64}", frame["transaction_sha256"])
        ):
            continue
        write_ok = any(
            isinstance(event, dict)
            and event.get("event") == "write_ok"
            and event.get("seq", 0) > frame.get("seq", 0)
            and event.get("session_generation") == generation
            and event.get("observed_route") == run.get("route")
            and event.get("transaction_sha256") == frame.get("transaction_sha256")
            for event in trace_events
        )
        if write_ok:
            return {
                "scenario": "reconnect_failover",
                "source_step_id": "basic_reconnect",
                "trace_sha256": digest,
                "frame_sha256": frame["frame_sha256"],
                "transaction_sha256": frame["transaction_sha256"],
                "frame_seq": frame["seq"],
                "session_generation": generation,
            }
    return None
