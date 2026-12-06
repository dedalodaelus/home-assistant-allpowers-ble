"""Extracted HIL CLI implementation helpers."""

from __future__ import annotations

from . import cli as _cli


def _probe_capture_command(
    api: _cli.HAClient, command: dict[str, _cli.Any]
) -> _cli.Any:
    try:
        return api.websocket([command])[0]
    except _cli.HAAPIError as ex:
        if ex.code in ("not_found", "expired"):
            raise _cli.HAAPIError(
                "The probe capture is missing or expired. Reopen only the "
                "intended Home Assistant form, then run probe-trace again.",
                code=ex.code,
            ) from ex
        raise


def _execute_probe_trace(
    api: _cli.HAClient, args: _cli.argparse.Namespace, environment: dict[str, _cli.Any]
) -> int:
    """Arm the real HA config-flow probe, never configure or connect via CLI."""
    if _cli.re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", args.scenario_id) is None:
        raise _cli.HAAPIError("Scenario ID must be 1-80 safe characters")
    listed = api.websocket([{"type": "allpowers_ble/hil/probe/list"}])[0]
    flow_id, token = _cli._select_probe(listed, args)
    run_id = _cli.new_run_id()
    start = api.websocket(
        [
            {
                "type": "allpowers_ble/hil/probe/arm",
                "flow_id": flow_id,
                "candidate_token": token,
                "run_id": run_id,
                "scenario_id": args.scenario_id,
                "requested_route": args.route,
            }
        ]
    )[0]
    if (
        not isinstance(start, dict)
        or start.get("schema_version") != 2
        or not isinstance(start.get("capture_id"), str)
        or not isinstance(start.get("ttl_seconds"), int)
    ):
        raise _cli.HAAPIError("Invalid private probe arming response")
    capture_id = start["capture_id"]
    session = {
        "schema_version": 1,
        "run_id": run_id,
        "scenario_id": args.scenario_id,
        "route": {
            "requested": args.route,
            "observed": {"verified": False, "value": None},
        },
        "device": {"unavailable_reason": "config_flow_entry_not_created"},
        "integration_build": environment["integration"],
        "qualification_status": "inconclusive",
        "reason": "private probe GATT observations are not physical HIL proof",
    }
    stop = {
        "type": "allpowers_ble/hil/probe/stop",
        "flow_id": flow_id,
        "capture_id": capture_id,
    }
    try:
        timestamp = _cli.datetime.now(_cli.UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
        output_dir = _cli.write_run(
            args.output_root, f"{timestamp}_{run_id}", environment, session
        )
    except _cli.HAAPIError:
        _cli._probe_capture_command(api, stop)
        raise
    _cli.present("Probe armed. Submit the ordinary matching Home Assistant form.")
    fetch = {
        "type": "allpowers_ble/hil/probe/fetch",
        "flow_id": flow_id,
        "capture_id": capture_id,
    }
    result: _cli.Any = None
    try:
        for _ in range(min(start["ttl_seconds"], 120) + 1):
            result = _cli._probe_capture_command(api, fetch)
            if isinstance(result, dict) and result.get("closed") is True:
                break
            _cli.sleep(1)
        else:
            result = _cli._probe_capture_command(api, stop)
    except KeyboardInterrupt, EOFError:
        result = _cli._probe_capture_command(api, stop)
    if not isinstance(result, dict):
        raise _cli.HAAPIError("Invalid final probe trace")
    _cli._validate_trace_result(
        result,
        run_id=run_id,
        scenario_id=args.scenario_id,
        capture_id=capture_id,
        requested_route=args.route,
        expected_version=2,
        expected_scope="config_probe",
    )

    if result["flow_id"] != flow_id:
        raise _cli.HAAPIError("Probe evidence belongs to another flow")
    _cli._save_private_trace(output_dir, result)
    _cli.present("Private config-flow probe saved to:", _cli.run_root(output_dir))
    _cli.present("Probe outcome:", result["probe_outcome"])
    _cli.present("Observed connection route:", result["observed_route"])
    _cli.present("Physical HIL qualification: not permitted")
    events = {row["event"] for row in result["events"]}
    required = {
        "probe_started",
        "connect_attempt",
        "write_attempt",
        "write_ok",
        "notification_received",
        "notification_decoded",
        "probe_status_received",
        "probe_succeeded",
    }
    return (
        0
        if (
            result["probe_outcome"] == "success"
            and result["capture_complete"]
            and result["frame_count"] >= 2
            and required.issubset(events)
        )
        else 2
    )


def _bronze_status_exchange(
    events: list[dict[str, _cli.Any]], frames: list[dict[str, _cli.Any]]
) -> tuple[
    dict[str, _cli.Any] | None,
    dict[str, _cli.Any] | None,
    dict[str, _cli.Any] | None,
    bool,
]:
    """Find a correlated status write, its completion, and a later decoded reply."""
    events = [event for event in events if isinstance(event, dict)]
    frames = [frame for frame in frames if isinstance(frame, dict)]
    status_tx = next(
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
    status_write_ok = next(
        (
            event
            for event in events
            if event.get("event") == "write_ok"
            and status_tx is not None
            and event.get("session_generation") == status_tx.get("session_generation")
            and event.get("transaction_id") == status_tx.get("transaction_id")
            and event.get("seq", 0) > status_tx.get("seq", 0)
        ),
        None,
    )
    decoded = next(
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
    write_failed = bool(
        status_tx is not None
        and any(
            event.get("event") == "write_error"
            and event.get("session_generation") == status_tx.get("session_generation")
            and event.get("transaction_id") == status_tx.get("transaction_id")
            and event.get("seq", 0) > status_tx.get("seq", 0)
            for event in events
        )
    )
    return status_tx, status_write_ok, decoded, write_failed


def _bronze_status_marker(api: _cli.HAClient, entry_id: str) -> dict[str, _cli.Any]:
    """Read the allowlisted current-session freshness marker for Bronze proof."""
    read_capabilities = getattr(api, "hil_capabilities", None)
    if not callable(read_capabilities):
        return {}
    try:
        snapshot = read_capabilities(entry_id)
    except _cli.HAAPIError:
        return {}
    if not isinstance(snapshot, dict):
        return {}
    return {
        "connected": snapshot.get("connected"),
        "status_fresh": snapshot.get("status_fresh"),
        "session_generation": snapshot.get("session_generation"),
        "status_notification_count": snapshot.get("status_notification_count"),
    }


def _bronze_status_freshness(
    before: dict[str, _cli.Any],
    after: dict[str, _cli.Any],
    decoded: dict[str, _cli.Any] | None,
    events: list[dict[str, _cli.Any]],
    *,
    capture_id: str,
) -> dict[str, _cli.Any] | None:
    """Bind a new same-session status notification to the sample window."""
    if (
        decoded is None
        or before.get("connected") is not True
        or after.get("connected") is not True
        or after.get("status_fresh") is not True
    ):
        return None
    generation = before.get("session_generation")
    count_before = before.get("status_notification_count")
    count_after = after.get("status_notification_count")
    measurement = decoded.get("status_measurement")
    started = [event for event in events if event.get("event") == "capture_started"]
    stopped = [event for event in events if event.get("event") == "capture_stopped"]
    if (
        type(generation) is not int
        or generation < 1
        or after.get("session_generation") != generation
        or decoded.get("session_generation") != generation
        or type(count_before) is not int
        or type(count_after) is not int
        or not 0 <= count_before < count_after <= 1_000_000_000
        or not isinstance(decoded.get("seq"), int)
        or not isinstance(decoded.get("utc"), str)
        or not isinstance(measurement, dict)
        or len(started) != 1
        or len(stopped) != 1
        or type(started[0].get("seq")) is not int
        or type(stopped[0].get("seq")) is not int
        or not started[0]["seq"] < decoded["seq"] < stopped[0]["seq"]
        or started[0].get("session_generation") != generation
    ):
        return None
    return {
        "capture_id": capture_id,
        "session_generation": generation,
        "status_notification_count_before": count_before,
        "status_notification_count_after": count_after,
        "decoded_response_seq": decoded["seq"],
        "decoded_response_at_utc": decoded["utc"],
        "capture_started_seq": started[0]["seq"],
        "capture_stopped_seq": stopped[0]["seq"],
        "status_measurement": measurement,
    }


def _execute_tier_suite(
    api: _cli.HAClient,
    args: _cli.argparse.Namespace,
    device: _cli.Device,
    environment: dict[str, _cli.Any],
    output_dir: _cli.Path,
    run_id: str,
    plan: dict[str, _cli.Any],
    capabilities: _cli.Mapping[str, _cli.Any] | None,
) -> int:
    """Keep the established CLI/test entry point for guided tier execution."""
    tier_services = _cli.TierExecutionServices(
        suite_services_factory=_cli._suite_services,
        scenario_controls=_cli._scenario_controls,
        execute_experimental_output_step=_cli._execute_experimental_output_step,
        pending_plan_status=_cli._pending_plan_status,
        persist_exclusion_snapshot=_cli._persist_exclusion_snapshot,
        bronze_status_exchange=_cli._bronze_status_exchange,
        bronze_status_freshness=_cli._bronze_status_freshness,
        bronze_status_marker=_cli._bronze_status_marker,
        candidate_step_needs_authorization=_cli._candidate_step_needs_authorization,
        collect_physical_inventory_preflight=_cli._collect_physical_inventory_preflight,
        reviewable_tier_step_artifact=_cli._reviewable_tier_step_artifact,
    )
    return _cli._run_tier_suite(
        api,
        args,
        device,
        environment,
        output_dir,
        run_id,
        plan,
        capabilities,
        tier_services,
    )


def _collect_physical_inventory_preflight(
    capabilities: _cli.Mapping[str, _cli.Any] | None,
    controls: dict[str, _cli.Any],
    *,
    prompt: _cli.Callable[..., str],
) -> dict[str, dict[str, str]]:
    """Collect an operator inspection gate, separate from independent review."""
    features = (
        capabilities.get("features", {}) if isinstance(capabilities, dict) else {}
    )
    if not isinstance(features, dict):
        return {}
    if capabilities is None:
        return {}
    control_keys = {
        "ac_output": "ac_output",
        "dc_output": "dc_output",
        "light_output": "light",
        "eco_mode": "eco_mode",
        "work_mode": "work_mode",
        "eco_timeout": "eco_timeout",
        "car_charger": "car_charger",
    }
    result: dict[str, dict[str, str]] = {}
    identity = " ".join(
        str(value)
        for value in (
            capabilities.get("model"),
            capabilities.get("hardware_revision"),
            capabilities.get("firmware_revision"),
        )
        if isinstance(value, str) and value
    )
    for feature, control_key in control_keys.items():
        facts = features.get(feature)
        control = controls.get(control_key)
        if (
            not isinstance(facts, dict)
            or facts.get("physical_presence") != "unknown"
            or facts.get("production_authorized") is not True
            or not isinstance(control, dict)
            or control.get("available") is not True
        ):
            continue
        try:
            answer = prompt(
                f"Physically inspect {identity}: confirm {feature} is present and belongs to this exact unit. Type PRESENT only after inspection (anything else leaves it blocked): ",
                choices=("PRESENT",),
            ).strip()
        except EOFError, KeyboardInterrupt:
            answer = ""
        if answer == "PRESENT":
            result[feature] = {
                "outcome": "present",
                "basis": "operator_physical_inspection",
            }
    return result


def _suite_services() -> _cli.SuiteServices:
    """Build the injected runtime dependencies for suite executors."""
    return _cli.SuiteServices(
        device_fingerprint=_cli._device_fingerprint,
        has_verified_telemetry=_cli._has_verified_telemetry,
        save_private_trace=_cli._save_private_trace,
        validate_trace_result=_cli._validate_trace_result,
        control_value_available=_cli._control_value_available,
        write_scenario_progress=_cli.write_scenario_progress,
        load_scenarios=_cli.load_scenarios,
        correlate_transaction=_cli.correlate_transaction,
        route_matches_request=_cli.route_matches_request,
        verdict=_cli.verdict,
        recovery_verdict=_cli.recovery_verdict,
        soak_verdict=_cli.soak_verdict,
        short_stability_verdict=_cli.short_stability_verdict,
        read_only_sample=_cli.read_only_sample,
        monotonic=_cli.monotonic,
        sleep=_cli.sleep,
        prompt=_cli._suite_prompt,
        datetime=_cli.datetime,
    )


def _suite_prompt(
    message: str,
    *,
    choices: tuple[str, ...] = (),
    default: str | None = None,
) -> str:
    """Route suite prompts through the active typed interaction adapter."""
    return _cli._cli_prompt(message, choices=choices, default=default)


def _reviewable_tier_step_artifact(
    *,
    parent_private: _cli.Path,
    child_private: _cli.Path,
    step_id: str,
    feature: str,
    checkpoint_rows: list[dict[str, _cli.Any]],
) -> dict[str, _cli.Any] | None:
    """Bind standard production-suite actions for offline physical review."""
    actions = []
    scenario_target = "light" if feature == "light_output" else feature
    setting_states: dict[str, dict[str, int | bool]] = {
        "eco_mode": {"on": True, "off": False},
        "car_charger": {"on": True, "off": False},
        "work_mode": {"mute": 0, "standard": 1, "fast": 2},
        "eco_timeout": {
            "one_hour": 1,
            "two_hours": 2,
            "four_hours": 4,
            "six_hours": 6,
        },
    }

    def protocol_state(value: _cli.Any) -> _cli.Any:
        if feature in setting_states and isinstance(value, str):
            return setting_states[feature].get(value)
        return value

    def physical_outcome(row: dict[str, _cli.Any]) -> str:
        value = row.get("physical_outcome")
        return (
            physical.get(value, "unable_to_observe")
            if isinstance(value, str)
            else "unable_to_observe"
        )

    for row in checkpoint_rows:
        if row.get("target") != scenario_target or row.get("outcome") != "pass":
            continue
        trace_name = row.get("trace")
        if not isinstance(trace_name, str):
            continue
        trace_dir = (child_private / trace_name).resolve()
        try:
            trace_dir.relative_to(child_private.resolve())
            trace = _cli.json.loads(
                (trace_dir / "trace.json").read_text(encoding="utf-8")
            )
            trace["events"] = [
                _cli.json.loads(line)
                for line in (trace_dir / "events.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line
            ]
            trace["frames"] = [
                _cli.json.loads(line)
                for line in (trace_dir / "frames.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line
            ]
        except OSError, ValueError, UnicodeError:
            continue
        evidence = []
        for filename in ("trace.json", "events.jsonl", "frames.jsonl"):
            source = trace_dir / filename
            if not source.is_file():
                continue
            relative = _cli.Path(
                _cli.os.path.relpath(source, parent_private)
            ).as_posix()
            evidence.append(
                {
                    "path": relative,
                    "sha256": _cli.hashlib.sha256(source.read_bytes()).hexdigest(),
                }
            )
        transaction = row.get("transaction")
        generation = row.get("session_generation")
        route = row.get("route")
        kind = (
            "output"
            if feature in {"ac_output", "dc_output", "light_output"}
            else "settings"
        )
        correlated = (
            _cli.correlate_transaction(trace, expected_generation=generation, kind=kind)
            if type(generation) is int
            else None
        )
        trace_valid = bool(
            evidence
            and trace.get("complete") is True
            and trace.get("dropped_events") == 0
            and trace.get("dropped_frames") == 0
            and route in {"local_adapter", "active_proxy"}
            and trace.get("observed_route") == route
            and type(generation) is int
            and isinstance(transaction, dict)
            and transaction.get("session_generation") == generation
            and correlated == transaction
        )
        actions.append(
            {
                "outcome": "confirmed" if trace_valid else "inconclusive",
                "confirmed": trace_valid,
                "trace_valid": trace_valid,
                "trace_complete": trace_valid,
                "route": route,
                "trace_route": trace.get("observed_route"),
                "session_generation": generation,
                "transaction": transaction,
                "trace_evidence": evidence,
            }
        )
    rows = [
        row
        for row in checkpoint_rows
        if row.get("target") == scenario_target and row.get("trace")
    ]
    physical = {"yes": "correct", "no": "incorrect"}
    output_feature = feature in {"ac_output", "dc_output", "light_output"}
    if not output_feature:
        if len(actions) != 2 or len(rows) != 2:
            return None
        initial = protocol_state(rows[0].get("pre_state"))
        target = protocol_state(rows[0].get("expected"))
        restored = protocol_state(rows[-1].get("post_state"))
        physical_change = physical_outcome(rows[0])
        physical_restore = physical_outcome(rows[-1])
        complete = (
            all(action.get("confirmed") is True for action in actions)
            and initial != target
            and restored == initial
            and physical_change == "correct"
            and physical_restore == "correct"
        )
        return {
            "schema_version": 1,
            "step_id": step_id,
            "initial_state": initial,
            "target_state": target,
            "restored_state": restored,
            "physical_change_outcome": physical_change,
            "physical_restore_outcome": physical_restore,
            "outcome": "pass" if complete else "inconclusive",
            "actions": actions,
        }
    if len(actions) != 4 or len(rows) != 4:
        return None
    output_cycles = [
        {
            "initial_state": protocol_state(rows[0].get("pre_state")),
            "target_state": protocol_state(rows[0].get("expected")),
            "change_action_index": 0,
            "restore_action_index": 1,
            "physical_change_outcome": physical_outcome(rows[0]),
            "physical_restore_outcome": physical_outcome(rows[1]),
        },
        {
            "initial_state": protocol_state(rows[1].get("pre_state")),
            "target_state": protocol_state(rows[1].get("expected")),
            "change_action_index": 1,
            "restore_action_index": 2,
            "physical_change_outcome": physical_outcome(rows[1]),
            "physical_restore_outcome": physical_outcome(rows[2]),
        },
    ]
    complete = (
        all(item.get("confirmed") is True for item in actions)
        and [row.get("expected") for row in rows] == ["on", "off", "on", "off"]
        and rows[0].get("pre_state") == "off"
        and rows[-1].get("post_state") == "off"
        and all(row.get("physical_outcome") == "yes" for row in rows)
    )
    return {
        "schema_version": 1,
        "step_id": step_id,
        "initial_state": protocol_state(rows[0].get("pre_state")),
        "target_state": protocol_state(rows[0].get("expected")),
        "restored_state": protocol_state(rows[-1].get("post_state")),
        "physical_change_outcome": physical_outcome(rows[0]),
        "physical_restore_outcome": physical_outcome(rows[-1]),
        "output_cycles": output_cycles,
        "final_restore_action_index": 3,
        "final_restore_outcome": physical_outcome(rows[-1]),
        "outcome": "pass" if complete else "inconclusive",
        "actions": actions,
    }
