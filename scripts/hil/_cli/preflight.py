"""Extracted HIL CLI implementation helpers."""

from __future__ import annotations

from . import common as _common

_SWITCH_CONTROLS = {"ac_output", "dc_output", "light", "eco_mode", "car_charger"}


def make_parser() -> _common.argparse.ArgumentParser:
    """Declare a small CLI; never accept tokens on the command line."""
    parser = _common.argparse.ArgumentParser(
        prog="python -m scripts.hil",
        description="Non-destructive ALLPOWERS HIL preflight and read-only collector",
    )
    common = _common.argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--ha-url",
        default=None,
        help="HA origin (or set HA_HIL_URL); never include tokens",
    )
    common.add_argument(
        "--allow-insecure-http",
        action="store_true",
        help="Explicitly allow plaintext HTTP to a remote HA server (unsafe)",
    )
    common.add_argument(
        "--device", help="Device index (1-based) or unambiguous model; not an entity ID"
    )
    common.add_argument(
        "--output-root",
        type=_common.Path,
        default=_common.Path("hil-results"),
        help="Local run directory",
    )
    common.add_argument(
        "--non-interactive", action="store_true", help="Never prompt for input"
    )
    common.add_argument(
        "--route",
        choices=("auto", "local_adapter", "active_proxy"),
        default="auto",
        help="Requested BLE route; never treated as proof of the actual route",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    report_parser = commands.add_parser(
        "report", help="Build a privacy-safe report offline"
    )
    report_parser.add_argument("run_directory", type=_common.Path)
    export_parser = commands.add_parser(
        "export", help="Preview and export public HIL evidence offline"
    )
    export_parser.add_argument("run_directory", type=_common.Path)
    export_parser.add_argument("--non-interactive", action="store_true")
    export_parser.add_argument("--confirm-export", action="store_true")
    import_parser = commands.add_parser(
        "import", help="Review and import a verified public HIL evidence ZIP"
    )
    import_parser.add_argument("archive", type=_common.Path)
    import_parser.add_argument("--matrix", type=_common.Path)
    import_modes = import_parser.add_mutually_exclusive_group()
    import_modes.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without writing (default)",
    )
    import_modes.add_argument(
        "--apply",
        action="store_true",
        help="Write reviewed evidence and matrix changes",
    )
    tiers_parser = commands.add_parser(
        "tiers", help="Calculate evidence-backed hardware support tiers as JSON"
    )
    tiers_parser.add_argument("--matrix", type=_common.Path)
    review_parser = commands.add_parser(
        "review", help="Attest physical observations for an imported HIL archive"
    )
    review_parser.add_argument("--matrix", type=_common.Path)
    review_parser.add_argument("--run-id", required=True)
    review_parser.add_argument(
        "--archive",
        type=_common.Path,
        help="Previously imported public ZIP, used to prepare the reviewed PR handoff",
    )
    review_parser.add_argument(
        "--tier",
        choices=("bronze", "silver", "gold", "platinum"),
        default="bronze",
        help="Support tier to review (Bronze remains the default)",
    )
    review_mode_input = review_parser.add_mutually_exclusive_group(required=True)
    review_mode_input.add_argument("--review-file", type=_common.Path)
    review_mode_input.add_argument(
        "--interactive",
        action="store_true",
        help="Interactively review an imported run offline",
    )
    review_mode = review_parser.add_mutually_exclusive_group()
    review_mode.add_argument("--dry-run", action="store_true")
    review_mode.add_argument("--apply", action="store_true")
    commands.add_parser(
        "doctor", parents=[common], help="Check read-only prerequisites"
    )
    commands.add_parser(
        "onboard",
        parents=[common],
        help="Interactively prepare, run, and review a contributor HIL session",
    )
    run_parser = commands.add_parser(
        "run",
        parents=[common],
        help="Capture a read-only snapshot or guided scenario suite",
    )
    run_parser.add_argument("--suite", choices=(*_common.SUITES, "all"))
    run_parser.add_argument(
        "--tier",
        choices=("bronze", "silver", "gold"),
        help="Build and persist a capability-aware guided tier plan",
    )
    run_parser.add_argument(
        "--allow-keepalive-disabled",
        action="store_true",
        help="Allow soak-24h to start while settings keepalive is disabled",
    )
    run_parser.add_argument(
        "--scenario-id",
        help="Select one declared scenario for outputs or settings",
    )
    run_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print scenario eligibility without contacting Home Assistant",
    )
    run_parser.add_argument(
        "--simulate",
        action="store_true",
        help="Run the offline transaction-safety rehearsal; no HA or hardware access",
    )
    run_parser.add_argument(
        "--list-suites", action="store_true", help="List available scenario suites"
    )
    run_parser.add_argument(
        "--resume", type=_common.Path, help="Resume a validated scenario run directory"
    )
    trace_parser = commands.add_parser(
        "trace",
        parents=[common],
        help="Private admin-only bounded runtime GATT capture",
    )
    trace_parser.add_argument("--duration", type=int, default=15)
    trace_parser.add_argument("--scenario-id", default="manual-runtime")
    probe_parser = commands.add_parser(
        "probe-trace",
        parents=[common],
        allow_abbrev=False,
        help="Admin-only capture of HA's existing config-flow GATT probe",
    )
    probe_parser.add_argument("--flow-id")
    probe_parser.add_argument("--candidate")
    probe_parser.add_argument("--scenario-id", default="manual-probe")
    return parser


def _shell_quote(value: str | _common.Path, *, powershell: bool | None = None) -> str:
    """Quote one argument for the current shell without expanding its contents."""
    use_powershell = _common.os.name == "nt" if powershell is None else powershell
    rendered = str(value)
    if use_powershell:
        return "'" + rendered.replace("'", "''") + "'"
    import shlex

    return shlex.quote(rendered)


def _shell_join(
    values: _common.Sequence[str | _common.Path], *, powershell: bool | None = None
) -> str:
    return " ".join(_shell_quote(value, powershell=powershell) for value in values)


def _control_value_available(
    key: str, state: dict[str, _common.Any], expected: str
) -> bool:
    """Validate switch values or a select's server-advertised options."""
    current = state.get("state")
    if key in _SWITCH_CONTROLS:
        return current in {"on", "off"} and expected in {"on", "off"}
    options = state.get("options")
    return isinstance(options, list) and current in options and expected in options


def _cli_prompt(
    message: str,
    *,
    choices: tuple[str, ...] = (),
    default: str | None = None,
    sensitive: bool = False,
) -> str:
    """Use typed prompts while preserving terminal and injected adapters."""
    return _common.prompt_text(
        message, choices=choices, default=default, sensitive=sensitive
    )


def _credential(args: _common.argparse.Namespace) -> tuple[str, str]:
    url = args.ha_url or _common.os.environ.get("HA_HIL_URL", "")
    if not url and getattr(args, "onboarding", False):
        url = _cli_prompt(
            "Home Assistant origin (for example https://home-assistant.local:8123): "
        ).strip()
    if not url:
        raise _common.HAAPIError(
            "Set --ha-url or HA_HIL_URL to your Home Assistant origin"
        )
    token = _common.os.environ.get("HA_HIL_TOKEN", "")
    if not token:
        if args.non_interactive:
            raise _common.HAAPIError("Set HA_HIL_TOKEN for non-interactive runs")
        token = _cli_prompt("Home Assistant long-lived access token: ", sensitive=True)
    return url, token


def _discovery(
    api: _common.HAClient,
) -> tuple[dict[str, _common.Any], dict[str, _common.Any] | None, list[_common.Device]]:
    config = api.config()
    _common.check_ha_version(config.get("version"))
    entities, devices, manifest, entries = api.discovery()
    return config, manifest, _common.find_devices(entities, devices, entries)


def _scenario_controls(
    api: _common.HAClient,
    device: _common.Device,
    capabilities: _common.Mapping[str, _common.Any] | None,
) -> dict[str, _common.Any]:
    """Record only safe control values and fail-closed eligibility decisions."""
    settings_controls = {"eco_mode", "car_charger", "work_mode", "eco_timeout"}
    result: dict[str, _common.Any] = {}
    for key in (
        "ac_output",
        "dc_output",
        "light",
        "eco_mode",
        "car_charger",
        "work_mode",
        "eco_timeout",
    ):
        entity_id = device.control_entities.get(key)
        if entity_id is None:
            observed: dict[str, _common.Any] = {
                "available": False,
                "state": None,
                "options": [],
            }
            availability_verified = key not in device.ambiguous_controls
        else:
            control_state = getattr(api, "control_state", None)
            if not callable(control_state):
                observed = {"available": False, "state": None, "options": []}
                availability_verified = False
            else:
                try:
                    observed = control_state(key, entity_id)
                    availability_verified = True
                except _common.HAAPIError:
                    observed = {"available": False, "state": None, "options": []}
                    availability_verified = False
        facts = capabilities or {}
        capability_flags = facts.get("capabilities", {})
        feature_facts = facts.get("features", {})
        settings_key = key in settings_controls
        feature_key = "light_output" if key == "light" else key
        feature = feature_facts.get(feature_key)
        candidate_observed = (
            _common._candidate_output_state(facts, feature_key)
            if not settings_key
            else {"available": False, "state": None, "options": []}
        )
        plan_observed = (
            candidate_observed if candidate_observed["available"] else observed
        )
        control_capable = _common.feature_write_authorized(
            facts,
            key,
            "write_settings_controls" if settings_key else "write_output_controls",
        )
        freshness = facts.get("settings_fresh" if settings_key else "status_fresh")
        runtime_ready = (
            feature.get("runtime_ready") is True if isinstance(feature, dict) else True
        )
        if key == "car_charger":
            control_capable = control_capable and capability_flags.get(
                "car_charger_enabled", False
            )
        result[key] = {
            **plan_observed,
            "availability_verified": availability_verified,
            "eligible": bool(
                facts.get("connected") is True
                and facts.get("pending_transaction") is False
                and freshness is True
                and runtime_ready
                and control_capable is True
                and observed["available"] is True
            ),
            "candidate_eligible": bool(
                not settings_key
                and facts.get("schema_version") == 2
                and facts.get("verified") is True
                and facts.get("identity_conflicted") is False
                and facts.get("connected") is True
                and facts.get("status_fresh") is True
                and facts.get("pending_transaction") is False
                and type(facts.get("session_generation")) is int
                and facts["session_generation"] >= 1
                and isinstance(feature, dict)
                and feature.get("physical_presence") == "present"
                and feature.get("candidate_hil_eligible") is True
                and feature.get("production_authorized") is False
                and feature.get("runtime_ready") is True
                and candidate_observed["available"] is True
                and candidate_observed.get("state") in {"on", "off"}
            ),
        }
    return result


def _persist_exclusion_snapshot(
    output_dir: _common.Path,
    *,
    capabilities: _common.Mapping[str, _common.Any] | None,
    controls: dict[str, _common.Any],
    planned_step: dict[str, _common.Any],
) -> bool:
    """Atomically bind the current exclusion decision to its source snapshot."""
    import secrets

    session_path = output_dir / "session.json"
    temporary_path: _common.Path | None = None
    try:
        metadata = session_path.lstat()
        if not _common.stat.S_ISREG(metadata.st_mode) or metadata.st_size > 1024 * 1024:
            return False
        saved_session = _common.json.loads(session_path.read_text(encoding="utf-8"))
        saved_plan = saved_session.get("test_plan")
        saved_steps = saved_plan.get("steps") if isinstance(saved_plan, dict) else None
        if not isinstance(saved_steps, list):
            return False
        for index, step in enumerate(saved_steps):
            if isinstance(step, dict) and step.get("id") == "car_charger_reversal":
                saved_steps[index] = planned_step
                break
        else:
            return False
        saved_session["runtime_capabilities"] = capabilities
        saved_session["controls"] = controls
        encoded = (
            _common.json.dumps(
                saved_session, indent=2, sort_keys=True, ensure_ascii=True
            )
            + "\n"
        ).encode("utf-8")
        temporary_path = output_dir / f".session.{secrets.token_hex(8)}.tmp"
        descriptor = _common.os.open(
            temporary_path,
            _common.os.O_CREAT | _common.os.O_EXCL | _common.os.O_WRONLY,
            0o600,
        )
        with _common.os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            _common.os.fsync(stream.fileno())
        _common.os.replace(temporary_path, session_path)
        return True
    except OSError, UnicodeError, ValueError, TypeError, AttributeError:
        return False
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


def _pending_plan_status(step: dict[str, _common.Any]) -> tuple[str, str]:
    """Explain checks that still need evidence separately from hard blockers."""
    if step.get("eligibility") != "blocked":
        return str(step.get("eligibility", "blocked")), "; ".join(
            step.get("reasons", [])
        )
    reasons = set(step.get("reasons", []))
    pending = {
        "connected GATT route has not been verified",
        "candidate needs a fresh, single-use backend HIL grant",
    }
    if reasons and reasons <= pending:
        return "pending verification/consent", "; ".join(sorted(reasons))
    return "blocked", "; ".join(sorted(reasons))


def _candidate_step_needs_authorization(
    step: dict[str, _common.Any],
    capabilities: _common.Mapping[str, _common.Any] | None,
    controls: dict[str, _common.Any],
    observed_route: str | None,
) -> bool:
    """Recognize an otherwise eligible output candidate awaiting its backend grant."""
    feature = step.get("feature")
    if feature not in {"ac_output", "dc_output", "light_output"}:
        return False
    snapshot = capabilities if isinstance(capabilities, dict) else {}
    features = snapshot.get("features", {})
    facts = features.get(feature, {}) if isinstance(features, dict) else {}
    control_key = "light" if feature == "light_output" else feature
    control = controls.get(control_key, {})
    if not isinstance(facts, dict) or not isinstance(control, dict):
        return False
    reasons = set(step.get("reasons", []))
    reasons.discard("candidate needs a fresh, single-use backend HIL grant")
    return bool(
        facts.get("physical_presence") == "present"
        and facts.get("candidate_hil_eligible") is True
        and facts.get("production_authorized") is not True
        and control.get("candidate_eligible") is True
        and observed_route in {"local_adapter", "active_proxy"}
        and not reasons
    )


def _device_fingerprint(
    run_id: str, device: _common.Device, ha_origin: str, requested_route: str = "auto"
) -> str:
    """Create a run-scoped device/server fingerprint without persisting IDs."""
    material = f"{run_id}\0{ha_origin}\0{requested_route}\0{device.config_entry_id or ''}\0{device.device_id}".encode()
    return _common.hashlib.sha256(material).hexdigest()


def _has_verified_telemetry(snapshot: _common.Any) -> bool:
    """Require at least one finite numeric physical measurement per sample."""
    measurement_keys = {"battery", "input_power", "output_power", "remaining_time"}
    return isinstance(snapshot, dict) and any(
        isinstance(record, dict)
        and record.get("verified") is True
        and record.get("source") == "ha_rest_entity_state"
        and type(record.get("value")) in (int, float)
        and _common.math.isfinite(record["value"])
        for key, record in snapshot.items()
        if key in measurement_keys
    )


def _device_list(devices: list[_common.Device]) -> None:
    _common.present(f"ALLPOWERS devices: {len(devices)}")
    for index, device in enumerate(devices, start=1):
        _common.present(
            f"  [{index}] {device.model} "
            f"(hardware {device.hardware or 'unknown'}, "
            f"firmware {device.firmware or 'unknown'}, "
            f"integration {device.entry_state or 'unverified'})"
        )


def _select_probe(
    listed: _common.Any, args: _common.argparse.Namespace
) -> tuple[str, str]:
    """Select only server-issued opaque tokens, never a BLE address."""

    available = _probe_candidates(listed)
    if args.flow_id is not None:
        available = [item for item in available if item[0] == args.flow_id]
    if args.candidate is not None:
        if args.candidate.isdecimal():
            if args.flow_id is None and len({item[0] for item in available}) > 1:
                raise _common.HAAPIError(
                    "Numeric --candidate is ambiguous across flows; select "
                    "--flow-id, or omit "
                    "--candidate to choose interactively. Reopen only the "
                    "intended form if you cannot verify the flow."
                )
            index = int(args.candidate)
            available = [available[index - 1]] if 1 <= index <= len(available) else []
        else:
            available = [item for item in available if item[1] == args.candidate]
    if not available:
        raise _common.HAAPIError("No eligible config-flow probe; open a HA form first")
    if len(available) == 1:
        return available[0][:2]
    if args.non_interactive:
        raise _common.HAAPIError(
            "Multiple probe candidates; select --flow-id and --candidate, "
            "or run interactively to choose from the current listing"
        )
    if len({item[0] for item in available}) > 1:
        _common.present(
            "Flow source/step metadata does not identify a device. If you "
            "cannot verify the intended form, reopen only that form."
        )
    for _, _, label, flow_number, source, step, candidate_number in available:
        _common.present(
            f"  [{candidate_number}] Flow {flow_number} — {source}/{step} — {label}"
        )
    choice = _cli_prompt(
        "Select global candidate number from this listing after verifying "
        "the intended Home Assistant form: "
    ).strip()
    selected = (
        next(
            (item for item in available if item[6] == int(choice)),
            None,
        )
        if choice.isdecimal()
        else None
    )
    if selected is None:
        raise _common.HAAPIError("Invalid probe selection")
    return selected[:2]


def _probe_candidates(
    listed: _common.Any,
) -> list[tuple[str, str, str, int, str, str, int]]:
    if not isinstance(listed, dict) or not isinstance(listed.get("flows"), list):
        raise _common.HAAPIError("Invalid probe list response")
    flows = listed["flows"]
    if len(flows) > 64:
        raise _common.HAAPIError("Too many eligible probe flows")
    available: list[tuple[str, str, str, int, str, str, int]] = []
    global_ordinal = 0
    for flow_ordinal, flow in enumerate(flows, start=1):
        if (
            not isinstance(flow, dict)
            or not isinstance(flow.get("flow_id"), str)
            or not isinstance(flow.get("candidates"), list)
            or len(flow["candidates"]) > 32
        ):
            raise _common.HAAPIError("Invalid eligible probe flow")
        source = flow.get("source")
        safe_source = (
            source if source in ("bluetooth", "user", "reconfigure") else "other"
        )
        step = flow.get("step")
        safe_step = step if step in ("confirm", "user", "reconfigure") else "unknown"
        for candidate in flow["candidates"]:
            if (
                not isinstance(candidate, dict)
                or not isinstance(candidate.get("token"), str)
                or not isinstance(candidate.get("label"), str)
                or _common.re.fullmatch(r"Candidate [1-9][0-9]*", candidate["label"])
                is None
            ):
                raise _common.HAAPIError("Invalid opaque probe candidate")
            global_ordinal += 1
            available.append(
                (
                    flow["flow_id"],
                    candidate["token"],
                    candidate["label"],
                    flow_ordinal,
                    safe_source,
                    safe_step,
                    global_ordinal,
                )
            )
    return available
