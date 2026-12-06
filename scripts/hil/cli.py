"""HIL CLI setup, device selection, common preflight, and dispatch."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import hashlib
import json  # noqa: F401 - shared module object used by trace.py and CLI tests
import math
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
from time import monotonic, sleep
from typing import Any, Callable

from .api import HAAPIError, HAClient
from .capabilities import feature_write_authorized
from .evidence import export_archive, write_report
from .experimental_output import (
    _candidate_output_state,
    _execute_experimental_output_step,
)
from .interaction import (
    InteractionAdapter,
    interaction_available,
    present,
    prompt_text,
    use_interaction,
)
from .offline_commands import OfflineCommandServices, execute_offline_command
from .command_runtime import LiveCommandServices
from .live_commands import execute_live_command as _execute_live_command
from .importer import import_archive
from .tier_reviews import _isolated_run_summary, _isolated_run_tier  # noqa: F401
from .discovery import Device, choose_device, find_devices
from scripts.git import run_git_process
from .environment import (
    build_environment,
    build_session,
    check_ha_version,
    evaluate_preflight,
    new_run_id,
    read_only_sample,
    unknown,
)
from .onboard import assess_run_gate
from .storage import (
    load_scenario_checkpoint,
    run_root,
    write_run,
    write_scenario_progress,
)
from .runner import (
    correlate_transaction,
    plan as plan_scenarios,
    plan_as_dict,
    recovery_verdict,
    route_matches_request,
    soak_verdict,
    short_stability_verdict,
    verdict,
)
from .scenarios import SUITES, load_scenarios
from .suite_runtime import SuiteServices
from .trace import (
    _save_private_trace,
    _validate_trace_result,
)
from .tier_execution import run_tier_suite as _run_tier_suite
from .tier_runtime import TierExecutionServices

_SWITCH_CONTROLS = {"ac_output", "dc_output", "light", "eco_mode", "car_charger"}


def _shell_quote(value: str | Path, *, powershell: bool | None = None) -> str:
    """Quote one argument for the current shell without expanding its contents."""
    use_powershell = os.name == "nt" if powershell is None else powershell
    rendered = str(value)
    if use_powershell:
        return "'" + rendered.replace("'", "''") + "'"
    import shlex

    return shlex.quote(rendered)


def _shell_join(values: Sequence[str | Path], *, powershell: bool | None = None) -> str:
    return " ".join(_shell_quote(value, powershell=powershell) for value in values)


def _control_value_available(key: str, state: dict[str, Any], expected: str) -> bool:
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
    return prompt_text(message, choices=choices, default=default, sensitive=sensitive)


def make_parser() -> argparse.ArgumentParser:
    """Declare a small CLI; never accept tokens on the command line."""
    parser = argparse.ArgumentParser(
        prog="python -m scripts.hil",
        description="Non-destructive ALLPOWERS HIL preflight and read-only collector",
    )
    common = argparse.ArgumentParser(add_help=False)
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
        type=Path,
        default=Path("hil-results"),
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
    report_parser.add_argument("run_directory", type=Path)
    export_parser = commands.add_parser(
        "export", help="Preview and export public HIL evidence offline"
    )
    export_parser.add_argument("run_directory", type=Path)
    export_parser.add_argument("--non-interactive", action="store_true")
    export_parser.add_argument("--confirm-export", action="store_true")
    import_parser = commands.add_parser(
        "import", help="Review and import a verified public HIL evidence ZIP"
    )
    import_parser.add_argument("archive", type=Path)
    import_parser.add_argument("--matrix", type=Path)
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
    tiers_parser.add_argument("--matrix", type=Path)
    review_parser = commands.add_parser(
        "review", help="Attest physical observations for an imported HIL archive"
    )
    review_parser.add_argument("--matrix", type=Path)
    review_parser.add_argument("--run-id", required=True)
    review_parser.add_argument(
        "--archive",
        type=Path,
        help="Previously imported public ZIP, used to prepare the reviewed PR handoff",
    )
    review_parser.add_argument(
        "--tier",
        choices=("bronze", "silver", "gold", "platinum"),
        default="bronze",
        help="Support tier to review (Bronze remains the default)",
    )
    review_mode_input = review_parser.add_mutually_exclusive_group(required=True)
    review_mode_input.add_argument("--review-file", type=Path)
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
    run_parser.add_argument("--suite", choices=(*SUITES, "all"))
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
        "--resume", type=Path, help="Resume a validated scenario run directory"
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


def _credential(args: argparse.Namespace) -> tuple[str, str]:
    url = args.ha_url or os.environ.get("HA_HIL_URL", "")
    if not url and getattr(args, "onboarding", False):
        url = _cli_prompt(
            "Home Assistant origin (for example https://home-assistant.local:8123): "
        ).strip()
    if not url:
        raise HAAPIError("Set --ha-url or HA_HIL_URL to your Home Assistant origin")
    token = os.environ.get("HA_HIL_TOKEN", "")
    if not token:
        if args.non_interactive:
            raise HAAPIError("Set HA_HIL_TOKEN for non-interactive runs")
        token = _cli_prompt("Home Assistant long-lived access token: ", sensitive=True)
    return url, token


def _discovery(
    api: HAClient,
) -> tuple[dict[str, Any], dict[str, Any] | None, list[Device]]:
    config = api.config()
    check_ha_version(config.get("version"))
    entities, devices, manifest, entries = api.discovery()
    return config, manifest, find_devices(entities, devices, entries)


def _scenario_controls(
    api: HAClient,
    device: Device,
    capabilities: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Record only safe control values and fail-closed eligibility decisions."""
    settings_controls = {"eco_mode", "car_charger", "work_mode", "eco_timeout"}
    result: dict[str, Any] = {}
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
            observed: dict[str, Any] = {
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
                except HAAPIError:
                    observed = {"available": False, "state": None, "options": []}
                    availability_verified = False
        facts = capabilities or {}
        capability_flags = facts.get("capabilities", {})
        feature_facts = facts.get("features", {})
        settings_key = key in settings_controls
        feature_key = "light_output" if key == "light" else key
        feature = feature_facts.get(feature_key)
        candidate_observed = (
            _candidate_output_state(facts, feature_key)
            if not settings_key
            else {"available": False, "state": None, "options": []}
        )
        plan_observed = (
            candidate_observed if candidate_observed["available"] else observed
        )
        control_capable = feature_write_authorized(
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
    output_dir: Path,
    *,
    capabilities: Mapping[str, Any] | None,
    controls: dict[str, Any],
    planned_step: dict[str, Any],
) -> bool:
    """Atomically bind the current exclusion decision to its source snapshot."""
    import secrets

    session_path = output_dir / "session.json"
    temporary_path: Path | None = None
    try:
        metadata = session_path.lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 1024 * 1024:
            return False
        saved_session = json.loads(session_path.read_text(encoding="utf-8"))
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
            json.dumps(saved_session, indent=2, sort_keys=True, ensure_ascii=True)
            + "\n"
        ).encode("utf-8")
        temporary_path = output_dir / f".session.{secrets.token_hex(8)}.tmp"
        descriptor = os.open(
            temporary_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
        )
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, session_path)
        return True
    except OSError, UnicodeError, ValueError, TypeError, AttributeError:
        return False
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


def _pending_plan_status(step: dict[str, Any]) -> tuple[str, str]:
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
    step: dict[str, Any],
    capabilities: Mapping[str, Any] | None,
    controls: dict[str, Any],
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
    run_id: str, device: Device, ha_origin: str, requested_route: str = "auto"
) -> str:
    """Create a run-scoped device/server fingerprint without persisting IDs."""
    material = f"{run_id}\0{ha_origin}\0{requested_route}\0{device.config_entry_id or ''}\0{device.device_id}".encode()
    return hashlib.sha256(material).hexdigest()


def _has_verified_telemetry(snapshot: Any) -> bool:
    """Require at least one finite numeric physical measurement per sample."""
    measurement_keys = {"battery", "input_power", "output_power", "remaining_time"}
    return isinstance(snapshot, dict) and any(
        isinstance(record, dict)
        and record.get("verified") is True
        and record.get("source") == "ha_rest_entity_state"
        and type(record.get("value")) in (int, float)
        and math.isfinite(record["value"])
        for key, record in snapshot.items()
        if key in measurement_keys
    )


def _device_list(devices: list[Device]) -> None:
    present(f"ALLPOWERS devices: {len(devices)}")
    for index, device in enumerate(devices, start=1):
        present(
            f"  [{index}] {device.model} "
            f"(hardware {device.hardware or 'unknown'}, "
            f"firmware {device.firmware or 'unknown'}, "
            f"integration {device.entry_state or 'unverified'})"
        )


def _select_probe(listed: Any, args: argparse.Namespace) -> tuple[str, str]:
    """Select only server-issued opaque tokens, never a BLE address."""
    if not isinstance(listed, dict) or not isinstance(listed.get("flows"), list):
        raise HAAPIError("Invalid probe list response")
    flows = listed["flows"]
    if len(flows) > 64:
        raise HAAPIError("Too many eligible probe flows")
    available: list[tuple[str, str, str, int, str, str, int]] = []
    global_ordinal = 0
    for flow_ordinal, flow in enumerate(flows, start=1):
        if (
            not isinstance(flow, dict)
            or not isinstance(flow.get("flow_id"), str)
            or not isinstance(flow.get("candidates"), list)
            or len(flow["candidates"]) > 32
        ):
            raise HAAPIError("Invalid eligible probe flow")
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
                or re.fullmatch(r"Candidate [1-9][0-9]*", candidate["label"]) is None
            ):
                raise HAAPIError("Invalid opaque probe candidate")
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
    if args.flow_id is not None:
        available = [item for item in available if item[0] == args.flow_id]
    if args.candidate is not None:
        if args.candidate.isdecimal():
            if args.flow_id is None and len({item[0] for item in available}) > 1:
                raise HAAPIError(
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
        raise HAAPIError("No eligible config-flow probe; open a HA form first")
    if len(available) == 1:
        return available[0][:2]
    if args.non_interactive:
        raise HAAPIError(
            "Multiple probe candidates; select --flow-id and --candidate, "
            "or run interactively to choose from the current listing"
        )
    if len({item[0] for item in available}) > 1:
        present(
            "Flow source/step metadata does not identify a device. If you "
            "cannot verify the intended form, reopen only that form."
        )
    for _, _, label, flow_number, source, step, candidate_number in available:
        present(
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
        raise HAAPIError("Invalid probe selection")
    return selected[:2]


def _probe_capture_command(api: HAClient, command: dict[str, Any]) -> Any:
    try:
        return api.websocket([command])[0]
    except HAAPIError as ex:
        if ex.code in ("not_found", "expired"):
            raise HAAPIError(
                "The probe capture is missing or expired. Reopen only the "
                "intended Home Assistant form, then run probe-trace again.",
                code=ex.code,
            ) from ex
        raise


def _execute_probe_trace(
    api: HAClient, args: argparse.Namespace, environment: dict[str, Any]
) -> int:
    """Arm the real HA config-flow probe, never configure or connect via CLI."""
    if re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", args.scenario_id) is None:
        raise HAAPIError("Scenario ID must be 1-80 safe characters")
    listed = api.websocket([{"type": "allpowers_ble/hil/probe/list"}])[0]
    flow_id, token = _select_probe(listed, args)
    run_id = new_run_id()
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
        raise HAAPIError("Invalid private probe arming response")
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
        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
        output_dir = write_run(
            args.output_root, f"{timestamp}_{run_id}", environment, session
        )
    except HAAPIError:
        _probe_capture_command(api, stop)
        raise
    present("Probe armed. Submit the ordinary matching Home Assistant form.")
    fetch = {
        "type": "allpowers_ble/hil/probe/fetch",
        "flow_id": flow_id,
        "capture_id": capture_id,
    }
    result: Any = None
    try:
        for _ in range(min(start["ttl_seconds"], 120) + 1):
            result = _probe_capture_command(api, fetch)
            if isinstance(result, dict) and result.get("closed") is True:
                break
            sleep(1)
        else:
            result = _probe_capture_command(api, stop)
    except KeyboardInterrupt, EOFError:
        result = _probe_capture_command(api, stop)
    if not isinstance(result, dict):
        raise HAAPIError("Invalid final probe trace")
    _validate_trace_result(
        result,
        run_id=run_id,
        scenario_id=args.scenario_id,
        capture_id=capture_id,
        requested_route=args.route,
        expected_version=2,
        expected_scope="config_probe",
    )

    if result["flow_id"] != flow_id:
        raise HAAPIError("Probe evidence belongs to another flow")
    _save_private_trace(output_dir, result)
    present("Private config-flow probe saved to:", run_root(output_dir))
    present("Probe outcome:", result["probe_outcome"])
    present("Observed connection route:", result["observed_route"])
    present("Physical HIL qualification: not permitted")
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
    events: list[dict[str, Any]], frames: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None, bool]:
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


def _bronze_status_marker(api: HAClient, entry_id: str) -> dict[str, Any]:
    """Read the allowlisted current-session freshness marker for Bronze proof."""
    read_capabilities = getattr(api, "hil_capabilities", None)
    if not callable(read_capabilities):
        return {}
    try:
        snapshot = read_capabilities(entry_id)
    except HAAPIError:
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
    before: dict[str, Any],
    after: dict[str, Any],
    decoded: dict[str, Any] | None,
    events: list[dict[str, Any]],
    *,
    capture_id: str,
) -> dict[str, Any] | None:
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
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    environment: dict[str, Any],
    output_dir: Path,
    run_id: str,
    plan: dict[str, Any],
    capabilities: Mapping[str, Any] | None,
) -> int:
    """Keep the established CLI/test entry point for guided tier execution."""
    tier_services = TierExecutionServices(
        suite_services_factory=_suite_services,
        scenario_controls=_scenario_controls,
        execute_experimental_output_step=_execute_experimental_output_step,
        pending_plan_status=_pending_plan_status,
        persist_exclusion_snapshot=_persist_exclusion_snapshot,
        bronze_status_exchange=_bronze_status_exchange,
        bronze_status_freshness=_bronze_status_freshness,
        bronze_status_marker=_bronze_status_marker,
        candidate_step_needs_authorization=_candidate_step_needs_authorization,
        collect_physical_inventory_preflight=_collect_physical_inventory_preflight,
        reviewable_tier_step_artifact=_reviewable_tier_step_artifact,
    )
    return _run_tier_suite(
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
    capabilities: Mapping[str, Any] | None,
    controls: dict[str, Any],
    *,
    prompt: Callable[..., str],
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


def _suite_services() -> SuiteServices:
    """Build the injected runtime dependencies for suite executors."""
    return SuiteServices(
        device_fingerprint=_device_fingerprint,
        has_verified_telemetry=_has_verified_telemetry,
        save_private_trace=_save_private_trace,
        validate_trace_result=_validate_trace_result,
        control_value_available=_control_value_available,
        write_scenario_progress=write_scenario_progress,
        load_scenarios=load_scenarios,
        correlate_transaction=correlate_transaction,
        route_matches_request=route_matches_request,
        verdict=verdict,
        recovery_verdict=recovery_verdict,
        soak_verdict=soak_verdict,
        short_stability_verdict=short_stability_verdict,
        read_only_sample=read_only_sample,
        monotonic=monotonic,
        sleep=sleep,
        prompt=_suite_prompt,
        datetime=datetime,
    )


def _suite_prompt(
    message: str,
    *,
    choices: tuple[str, ...] = (),
    default: str | None = None,
) -> str:
    """Route suite prompts through the active typed interaction adapter."""
    return _cli_prompt(message, choices=choices, default=default)


def _reviewable_tier_step_artifact(
    *,
    parent_private: Path,
    child_private: Path,
    step_id: str,
    feature: str,
    checkpoint_rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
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

    def protocol_state(value: Any) -> Any:
        if feature in setting_states and isinstance(value, str):
            return setting_states[feature].get(value)
        return value

    def physical_outcome(row: dict[str, Any]) -> str:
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
            trace = json.loads((trace_dir / "trace.json").read_text(encoding="utf-8"))
            trace["events"] = [
                json.loads(line)
                for line in (trace_dir / "events.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line
            ]
            trace["frames"] = [
                json.loads(line)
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
            relative = Path(os.path.relpath(source, parent_private)).as_posix()
            evidence.append(
                {
                    "path": relative,
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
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
            correlate_transaction(trace, expected_generation=generation, kind=kind)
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


def _execute_output_suite(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    environment: dict[str, Any],
    output_dir: Path,
    run_id: str,
) -> int:
    from .outputs import _execute_output_suite as execute_suite

    return execute_suite(
        api, args, device, environment, output_dir, run_id, _suite_services()
    )


def _execute_settings_write(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    scenario: Any,
    key: str,
    entity_id: str,
    target: str,
    expected_pre_state: str,
    generation: int,
    trace_name: str,
    on_update: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    from .settings import _execute_settings_write as execute_write

    return execute_write(
        api,
        args,
        device,
        output_dir,
        run_id,
        scenario,
        key,
        entity_id,
        target,
        expected_pre_state,
        generation,
        trace_name,
        on_update,
        _suite_services(),
    )


def _execute_settings_suite(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
) -> int:
    from .settings import _execute_settings_suite as execute_suite

    return execute_suite(api, args, device, output_dir, run_id, _suite_services())


def _execute_recovery_suite(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    resume_state: dict[str, Any] | None = None,
) -> int:
    from .recovery import _execute_recovery_suite as execute_suite

    return execute_suite(
        api, args, device, output_dir, run_id, _suite_services(), resume_state
    )


def _execute_soak_suite(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    resume_state: dict[str, Any] | None = None,
) -> int:
    from .soak import _execute_soak_suite as execute_suite

    return execute_suite(
        api, args, device, output_dir, run_id, _suite_services(), resume_state
    )


def execute(
    args: argparse.Namespace,
    *,
    repo_root: Path | None = None,
    interaction: InteractionAdapter | None = None,
) -> int:
    """Execute a command with an optional presentation/input adapter."""
    with use_interaction(interaction):
        return _execute_command(args, repo_root=repo_root)


def _execute_command(args: argparse.Namespace, *, repo_root: Path | None = None) -> int:
    """Execute a validated command; credentials stay in memory for live commands."""
    from scripts.hil._qualification.context import resolve_root

    root = resolve_root(repo_root)
    if args.command in {"import", "tiers", "review"} and args.matrix is None:
        args.matrix = root / "tests" / "hil" / "qualification_matrix.json"
    if args.command == "onboard":
        if args.non_interactive or not interaction_available():
            raise HAAPIError("Onboarding requires an interactive terminal")
        args.onboarding = True
        args.command = "run"
        args.suite = "read-only"
        args.tier = None
        args.list_suites = False
        args.resume = None
        args.simulate = False
        args.dry_run = False
        args.scenario_id = None
        args.allow_keepalive_disabled = False
    offline_result = execute_offline_command(
        args,
        root,
        OfflineCommandServices(
            import_archive=import_archive,
            current_feature_branch=_current_feature_branch,
            print_import_resume_commands=_print_import_resume_commands,
            review_evidence_paths=_review_evidence_paths,
            review_checkout_safe=_review_checkout_safe,
            onboard_import_review=_onboard_import_review,
            write_report=write_report,
            export_archive=export_archive,
            prompt=_cli_prompt,
        ),
    )
    if offline_result is not None:
        return offline_result
    return _execute_live_command(
        args,
        root,
        LiveCommandServices(
            ha_client=HAClient,
            credential=_credential,
            discovery=_discovery,
            device_list=_device_list,
            device_fingerprint=_device_fingerprint,
            execute_probe_trace=_execute_probe_trace,
            execute_tier_suite=_execute_tier_suite,
            execute_output_suite=_execute_output_suite,
            execute_settings_suite=_execute_settings_suite,
            execute_recovery_suite=_execute_recovery_suite,
            execute_soak_suite=_execute_soak_suite,
            onboard_export=_onboard_export,
            pending_plan_status=_pending_plan_status,
            scenario_controls=_scenario_controls,
            shell_join=_shell_join,
            shell_quote=_shell_quote,
            save_private_trace=_save_private_trace,
            validate_trace_result=_validate_trace_result,
            build_environment=build_environment,
            build_session=build_session,
            evaluate_preflight=evaluate_preflight,
            choose_device=choose_device,
            datetime=datetime,
            load_scenario_checkpoint=load_scenario_checkpoint,
            load_scenarios=load_scenarios,
            new_run_id=new_run_id,
            plan_as_dict=plan_as_dict,
            plan_scenarios=plan_scenarios,
            read_only_sample=read_only_sample,
            run_root=run_root,
            sleep=sleep,
            unknown=unknown,
            write_run=write_run,
            suites=SUITES,
            prompt=_cli_prompt,
        ),
    )


def _onboard_export(
    output_dir: Path,
    run_result: int,
    *,
    requested_tier: str = "bronze",
    device: str | None = None,
    route: str = "auto",
    ha_url: str = "",
    output_root: Path | None = None,
    resume_command: str | None = None,
    repo_root: Path | None = None,
) -> int:
    """Gate the run before offering a local privacy-reviewed export."""
    execution_path = output_dir / "tier-execution.json"
    blockers = assess_run_gate(
        output_dir,
        run_result=run_result,
        requested_tier=requested_tier,
        status_exchange=_bronze_status_exchange,
    )
    if execution_path.is_file():
        try:
            execution = json.loads(execution_path.read_text(encoding="utf-8"))
        except OSError, json.JSONDecodeError:
            execution = {}
        routes = (
            execution.get("verified_routes", []) if isinstance(execution, dict) else []
        )
        if isinstance(routes, list):
            observed = sorted(
                route for route in routes if route in {"local_adapter", "active_proxy"}
            )
            present(
                "Observed connected BLE route:",
                ", ".join(observed) if observed else "unknown / not proven",
            )
    if blockers:
        present("\nTEST GATE: FAILED — onboarding stopped before export.")
        for blocker in blockers:
            present(
                f"  {blocker['step_id']}: {blocker['outcome']} — "
                f"{blocker['reason']}\n    Evidence: {blocker['evidence']}"
            )
        present(
            "No ZIP export prompt, import, review, or PR guidance was started. "
            "Private evidence remains local."
        )
        if resume_command is not None and requested_tier == "platinum":
            try:
                _, checkpoint = load_scenario_checkpoint(output_dir)
            except HAAPIError:
                checkpoint = None
            resumable = bool(
                isinstance(checkpoint, dict)
                and checkpoint.get("scenario_id") == "soak_24h_observation"
                and isinstance(checkpoint.get("steps"), list)
                and checkpoint["steps"]
                and not any(
                    isinstance(step, dict) and step.get("outcome") == "pass"
                    for step in checkpoint["steps"]
                )
            )
            if resumable:
                present("To resume the existing Platinum soak, run:")
                present(resume_command)
        rerun = ["python", "-m", "scripts.hil", "onboard"]
        if device:
            rerun.extend(("--device", device))
        rerun.extend(("--route", route))
        if ha_url:
            rerun.extend(("--ha-url", ha_url))
        if output_root is not None:
            rerun.extend(("--output-root", str(output_root.resolve())))
        doctor = ["python", "-m", "scripts.hil", "doctor"]
        if device:
            doctor.extend(("--device", device))
        doctor.extend(("--route", route))
        if ha_url:
            doctor.extend(("--ha-url", ha_url))
        present("\nTo diagnose and rerun after addressing the reported requirement:")
        present("  " + _shell_join(doctor))
        present("  " + _shell_join(rerun))
        present("  python -m scripts.hil report " + _shell_quote(output_dir.resolve()))
        present("  python -m scripts.hil export " + _shell_quote(output_dir.resolve()))
        return 2

    present(
        "TEST GATE: PASS (eligible for explicit operator attestation or separate "
        "independent evidence review; not a hardware qualification)."
    )
    report_path = write_report(output_dir)
    report_path = report_path.resolve()
    present("Report:", report_path)
    try:
        report_text = report_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as ex:
        present("Unable to display the generated public report:", ex)
        return 2
    present("Report excerpt (generated from public/report.md):")
    excerpt = report_text[:12000]
    present(excerpt)
    if len(report_text) > len(excerpt):
        present("[report excerpt truncated]")
    present(
        "The verified ZIP is an acquisition snapshot, not a qualification. "
        "Review and tier evaluation happen after explicit import."
    )
    if not (output_dir / "session.json").is_file():
        present("No valid private run is available for export.")
        return 2
    try:
        export_choice = (
            _cli_prompt(
                "Review and create a privacy-safe evidence ZIP now? [y/N]: ",
                choices=("y", "yes", "n", "no"),
                default="n",
            )
            .strip()
            .casefold()
        )
    except EOFError, KeyboardInterrupt:
        return run_result or 2
    if export_choice not in {"y", "yes"}:
        present("No archive created. The private run remains on this machine.")
        return 2
    try:
        export_archive(output_dir, confirmed=False)
    except HAAPIError as ex:
        if str(ex) != "Export requires explicit confirmation":
            present("The available run could not be exported:", ex)
            return run_result or 2
    try:
        confirmed = (
            _cli_prompt(
                "Type EXPORT after reviewing the ZIP contents to create it locally: ",
                choices=("EXPORT",),
            ).strip()
            == "EXPORT"
        )
    except EOFError, KeyboardInterrupt:
        return run_result or 2
    if not confirmed:
        present("Export cancelled; no archive created.")
        return 2
    try:
        archive_path = export_archive(output_dir, confirmed=True)
        from .evidence import verify_public_archive

        verify_public_archive(archive_path)
    except HAAPIError as ex:
        present("The reviewed archive could not be created or verified:", ex)
        return 2
    present("Privacy-safe HIL evidence archive written:", archive_path.resolve())
    if _onboard_import_review(
        archive_path, output_dir, requested_tier, repo_root=repo_root
    ):
        return 0
    return 2


def _current_feature_branch(repo_root: Path) -> str | None:
    """Return a current safe branch name from a clean checkout, if available."""
    try:
        branch_output = run_git_process(
            ["branch", "--show-current"],
            cwd=repo_root,
            text=True,
            check=True,
            timeout=3,
        ).stdout
        if not isinstance(branch_output, str):
            return None
        branch = branch_output.strip()
        status = run_git_process(
            ["status", "--porcelain"],
            cwd=repo_root,
            text=True,
            check=True,
            timeout=3,
        ).stdout
    except OSError, subprocess.SubprocessError:
        return None
    if not isinstance(branch, str) or branch in {"", "devel", "main"} or status.strip():
        return None
    return branch


def _review_checkout_safe(
    repo_root: Path, matrix_path: Path, evidence_paths: list[str]
) -> bool:
    """Allow review writes only on a topic branch without unrelated changes."""
    try:
        allowed = {matrix_path.resolve().relative_to(repo_root.resolve()).as_posix()}
        if any(not isinstance(path, str) for path in evidence_paths):
            return False
        allowed.update(evidence_paths)
        branch_output = run_git_process(
            ["branch", "--show-current"],
            cwd=repo_root,
            text=True,
            check=True,
            timeout=3,
        ).stdout
        if not isinstance(branch_output, str):
            present("Cannot prepare a PR handoff from this checkout.")
            return False
        branch = branch_output.strip()
        status = run_git_process(
            ["status", "--porcelain=v1", "--untracked-files=all", "-z"],
            cwd=repo_root,
            check=True,
            timeout=3,
            text=False,
        ).stdout
    except OSError, subprocess.SubprocessError, ValueError:
        return False
    if branch in {"", "devel", "main"}:
        return False
    changed_paths: set[str] = set()
    if not isinstance(status, bytes):
        return False
    records = status.split(b"\0")
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        if len(record) < 4 or record[2:3] != b" ":
            return False
        status_code = record[:2]
        changed_paths.add(record[3:].decode("utf-8", errors="surrogateescape"))
        if b"R" in status_code or b"C" in status_code:
            if index >= len(records) or not records[index]:
                return False
            changed_paths.add(records[index].decode("utf-8", errors="surrogateescape"))
            index += 1
    return changed_paths <= allowed


def _review_evidence_paths(matrix_path: Path, run_id: str) -> list[str] | None:
    """Load matrix-referenced public paths after finding one target run."""
    try:
        matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    except OSError, UnicodeError, json.JSONDecodeError:
        return None
    return _matrix_evidence_paths(matrix, run_id)


def _matrix_evidence_paths(matrix: Any, run_id: str) -> list[str] | None:
    """Return only the target run's referenced evidence paths."""
    if not isinstance(matrix, dict) or not isinstance(matrix.get("revisions"), list):
        return None
    runs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for revision in matrix["revisions"]:
        if not isinstance(revision, dict) or not isinstance(revision.get("runs"), list):
            return None
        if any(not isinstance(run, dict) for run in revision["runs"]):
            return None
        runs.extend((revision, run) for run in revision["runs"])
    matches = [(revision, run) for revision, run in runs if run.get("run_id") == run_id]
    if len(matches) != 1:
        return None
    revision, run = matches[0]
    revision_id = revision.get("id")
    if (
        not isinstance(revision_id, str)
        or re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", revision_id) is None
        or re.fullmatch(r"archive-[a-f0-9]{64}", run_id) is None
    ):
        return None
    expected_run_dir = (
        PurePosixPath("tests/hil/fixtures") / revision_id / "runs" / run_id
    )
    evidence = run.get("evidence")
    if (
        not isinstance(evidence, list)
        or not evidence
        or any(not isinstance(path, str) for path in evidence)
    ):
        return None
    paths: list[str] = [path for path in evidence if isinstance(path, str)]
    feature_contracts = revision.get("feature_contract", {})
    if not isinstance(feature_contracts, dict):
        return None
    for contract in feature_contracts.values():
        if not isinstance(contract, dict):
            return None
        references = contract.get("evidence", [])
        if not isinstance(references, list) or any(
            not isinstance(path, str) for path in references
        ):
            return None
        paths.extend(
            reference
            for reference in references
            if PurePosixPath(reference).is_relative_to(expected_run_dir)
        )
    for section in (
        "bronze_evidence",
        "write_capabilities",
        "scenarios",
        "feature_presence",
    ):
        rows = run.get(section, {})
        if not isinstance(rows, dict):
            return None
        for record in rows.values():
            if not isinstance(record, dict):
                return None
            references = record.get("evidence", [])
            if not isinstance(references, list) or any(
                not isinstance(path, str) for path in references
            ):
                return None
            paths.extend(references)
    for reference in paths:
        relative = PurePosixPath(reference)
        if (
            "\\" in reference
            or relative.is_absolute()
            or any(part in {"", ".", ".."} for part in relative.parts)
            or not relative.is_relative_to(expected_run_dir)
        ):
            return None
    return paths


def _print_import_resume_commands(
    archive_path: Path,
    proposal: dict[str, Any],
    *,
    repo_root: Path,
    matrix_path: Path,
    requested_tier: str = "bronze",
) -> None:
    """Print safe, exact offline commands to continue an exported acquisition."""
    run_id = proposal["run_id"]
    archive_path = archive_path.resolve()
    suffix = run_id.removeprefix("archive-")[-8:]
    branch = f"feat/hil-evidence-{suffix}"
    worktree = repo_root.parent / f"{repo_root.name}-hil-{suffix}"
    try:
        matrix = matrix_path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        present(
            "Cannot resume safely: the qualification matrix is outside the checkout."
        )
        return
    present("The evidence ZIP is preserved; no tracked repository files were changed.")
    present("Continue in a clean worktree created from origin/devel:")
    present(
        "  "
        + _shell_join(
            [
                "git",
                "-C",
                repo_root,
                "worktree",
                "add",
                "-b",
                branch,
                worktree,
                "origin/devel",
            ]
        )
    )
    present("  cd " + _shell_quote(worktree))
    present(
        "  "
        + _shell_join(
            [
                "python",
                "-m",
                "scripts.hil",
                "import",
                archive_path,
                "--matrix",
                matrix,
                "--dry-run",
            ]
        )
    )
    present(
        "  "
        + _shell_join(
            [
                "python",
                "-m",
                "scripts.hil",
                "import",
                archive_path,
                "--matrix",
                matrix,
                "--apply",
            ]
        )
    )
    matrix_path = Path(matrix)
    if requested_tier in {"silver", "gold"}:
        present("  " + _review_resume_command(matrix_path, run_id))
        present(
            "  "
            + _review_resume_command(
                matrix_path, run_id, requested_tier, archive_path=archive_path
            )
        )
    else:
        present(
            "  "
            + _review_resume_command(matrix_path, run_id, archive_path=archive_path)
        )


def _review_resume_command(
    matrix_path: Path,
    run_id: str,
    tier: str = "bronze",
    *,
    archive_path: Path | None = None,
) -> str:
    command = (
        "python -m scripts.hil review --matrix "
        f"{_shell_quote(matrix_path)} --run-id {_shell_quote(run_id)} --interactive"
    )
    if tier != "bronze":
        command += " --tier " + _shell_quote(tier)
    if archive_path is not None:
        command += " --archive " + _shell_quote(archive_path.resolve())
    return command


def _print_offline_review_resume(
    matrix_path: Path,
    run_id: str,
    *,
    requested_tier: str,
    pending_tier: str,
    archive_path: Path | None = None,
) -> None:
    """Print the ordered commands needed to finish an imported review offline."""
    tiers = [pending_tier]
    if pending_tier == "bronze" and requested_tier in {"silver", "gold"}:
        tiers.append(requested_tier)
    present("To continue the offline review, run these commands in order:")
    for index, tier in enumerate(tiers):
        present(
            "  "
            + _review_resume_command(
                matrix_path,
                run_id,
                tier,
                archive_path=(archive_path if index == len(tiers) - 1 else None),
            )
        )


def _verified_review_stage_paths(
    matrix: dict[str, Any],
    matrix_path: Path,
    repo_root: Path,
    *,
    revision_id: str,
    run_id: str,
    tier: str = "bronze",
) -> list[str] | None:
    """Return only existing, digest-verified public files for one reviewed run."""
    from .importer import _reject_symlink_components
    from .review import CLAIMS

    if (
        re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", revision_id) is None
        or re.fullmatch(r"archive-[a-f0-9]{64}", run_id) is None
    ):
        return None
    matches = [
        run
        for revision in matrix.get("revisions", [])
        if isinstance(revision, dict) and revision.get("id") == revision_id
        for run in revision.get("runs", [])
        if isinstance(run, dict) and run.get("run_id") == run_id
    ]
    if len(matches) != 1:
        return None
    run = matches[0]
    # Verify every matrix artifact for a complete qualification view, but only
    # stage the target run's artifacts with this review.
    stage_references: set[str] = set()
    digests: dict[str, str] = {}
    try:
        for matrix_revision in matrix.get("revisions", []):
            if not isinstance(matrix_revision, dict):
                return None
            matrix_revision_id = matrix_revision.get("id")
            if (
                not isinstance(matrix_revision_id, str)
                or re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", matrix_revision_id)
                is None
            ):
                return None
            for matrix_run in matrix_revision.get("runs", []):
                if not isinstance(matrix_run, dict):
                    return None
                matrix_run_id = matrix_run.get("run_id")
                if (
                    not isinstance(matrix_run_id, str)
                    or re.fullmatch(r"archive-[a-f0-9]{64}", matrix_run_id) is None
                ):
                    return None
                references = matrix_run.get("evidence")
                if (
                    not isinstance(references, list)
                    or not references
                    or any(not isinstance(item, str) for item in references)
                    or len(set(references)) != len(references)
                ):
                    return None
                run_references = set(references)
                for section in (
                    "bronze_evidence",
                    "write_capabilities",
                    "scenarios",
                    "feature_presence",
                ):
                    rows = matrix_run.get(section)
                    if not isinstance(rows, dict):
                        continue
                    for item in rows.values():
                        evidence_refs = (
                            item.get("evidence") if isinstance(item, dict) else None
                        )
                        if isinstance(evidence_refs, list):
                            if any(
                                not isinstance(reference, str)
                                for reference in evidence_refs
                            ):
                                return None
                            run_references.update(evidence_refs)
                expected_run_dir = (
                    PurePosixPath("tests/hil/fixtures")
                    / matrix_revision_id
                    / "runs"
                    / matrix_run_id
                )
                for reference in run_references:
                    relative = PurePosixPath(reference)
                    if (
                        "\\" in reference
                        or relative.is_absolute()
                        or any(part in {"", ".", ".."} for part in relative.parts)
                        or not relative.is_relative_to(expected_run_dir)
                    ):
                        return None
                    target = repo_root.joinpath(*relative.parts)
                    _reject_symlink_components(target, repo_root)
                    metadata = target.lstat()
                    if not stat.S_ISREG(metadata.st_mode):
                        return None
                    if matrix_run_id == run_id:
                        digests[reference] = hashlib.sha256(
                            target.read_bytes()
                        ).hexdigest()
                if matrix_run_id == run_id:
                    stage_references.update(run_references)
            feature_contracts = matrix_revision.get("feature_contract", {})
            if not isinstance(feature_contracts, dict):
                return None
            source_runs = {
                item.get("run_id"): item
                for item in matrix_revision.get("runs", [])
                if isinstance(item, dict)
            }
            for feature, contract in feature_contracts.items():
                if (
                    not isinstance(feature, str)
                    or not isinstance(contract, dict)
                    or contract.get("status") != "excluded"
                    or contract.get("safely_disabled") is not True
                ):
                    return None
                contract_references = contract.get("evidence")
                review = contract.get("physical_review")
                reviewed_digests = (
                    review.get("evidence_sha256") if isinstance(review, dict) else None
                )
                if (
                    not isinstance(contract_references, list)
                    or len(contract_references) != 1
                    or any(not isinstance(item, str) for item in contract_references)
                    or not isinstance(review, dict)
                    or review.get("outcome") != "confirmed_pass"
                    or not isinstance(reviewed_digests, dict)
                    or set(reviewed_digests) != set(contract_references)
                ):
                    return None
                for reference in contract_references:
                    relative = PurePosixPath(reference)
                    fixture_prefix = (
                        PurePosixPath("tests/hil/fixtures") / matrix_revision_id
                    )
                    if (
                        "\\" in reference
                        or relative.is_absolute()
                        or any(part in {"", ".", ".."} for part in relative.parts)
                        or not relative.is_relative_to(fixture_prefix / "runs")
                    ):
                        return None
                    target = repo_root.joinpath(*relative.parts)
                    _reject_symlink_components(target, repo_root)
                    metadata = target.lstat()
                    if not stat.S_ISREG(metadata.st_mode):
                        return None
                    content = target.read_bytes()
                    digest = hashlib.sha256(content).hexdigest()
                    if reviewed_digests.get(reference) != digest:
                        return None
                    artifact = json.loads(content)
                    source_run_id = (
                        artifact.get("source_run_id")
                        if isinstance(artifact, dict)
                        else None
                    )
                    source_run = source_runs.get(source_run_id)
                    expected_source_dir = fixture_prefix / "runs" / str(source_run_id)
                    if (
                        source_run is None
                        or not isinstance(source_run_id, str)
                        or re.fullmatch(r"archive-[a-f0-9]{64}", source_run_id) is None
                        or not relative.is_relative_to(expected_source_dir)
                        or artifact.get("artifact_type") != "feature_contract"
                        or artifact.get("revision_id") != matrix_revision_id
                        or artifact.get("model") != matrix_revision.get("model")
                        or artifact.get("hardware_revision")
                        != matrix_revision.get("hardware_version")
                        or artifact.get("feature") != feature
                        or artifact.get("safely_disabled") is not True
                        or artifact.get("rationale") != contract.get("rationale")
                        or artifact.get("source_archive_sha256")
                        != source_run.get("archive_sha256")
                    ):
                        return None
                    if matrix_revision_id == revision_id and source_run_id == run_id:
                        digests[reference] = digest
                        stage_references.add(reference)
    except HAAPIError, OSError, ValueError:
        return None

    if tier == "bronze":
        bronze = run.get("bronze_evidence")
        if not isinstance(bronze, dict) or set(bronze) != set(CLAIMS):
            return None
        for claim in CLAIMS:
            item = bronze.get(claim)
            review = item.get("physical_review") if isinstance(item, dict) else None
            claim_refs = item.get("evidence") if isinstance(item, dict) else None
            if (
                not isinstance(item, dict)
                or item.get("status") != "pass"
                or not isinstance(review, dict)
                or review.get("outcome") != "confirmed_pass"
                or not isinstance(review.get("reviewed_by"), str)
                or not review["reviewed_by"].strip()
                or not isinstance(claim_refs, list)
                or not claim_refs
                or any(
                    not isinstance(reference, str) or reference not in digests
                    for reference in claim_refs
                )
                or review.get("evidence_sha256")
                != {reference: digests[reference] for reference in sorted(claim_refs)}
                or item.get("claim_artifact") not in claim_refs
            ):
                return None
    elif tier in {"silver", "gold"}:
        controls = run.get("write_capabilities")
        scenarios = run.get("scenarios")
        if not isinstance(controls, dict) or not isinstance(scenarios, dict):
            return None
        reviewed_controls = [
            item
            for item in controls.values()
            if isinstance(item, dict)
            and item.get("status") == "pass"
            and isinstance(item.get("physical_review"), dict)
        ]
        reviewed_scenarios = [
            item
            for item in scenarios.values()
            if isinstance(item, dict)
            and item.get("status") == "pass"
            and isinstance(item.get("physical_review"), dict)
        ]
        if not reviewed_controls and not reviewed_scenarios:
            return None
    else:
        return None
    try:
        matrix_relative = matrix_path.relative_to(repo_root).as_posix()
        _reject_symlink_components(matrix_path, repo_root)
    except HAAPIError, OSError, ValueError:
        return None
    return [matrix_relative, *sorted(stage_references)]


def _onboard_import_review(
    archive_path: Path,
    output_dir: Path,
    requested_tier: str,
    *,
    repo_root: Path | None = None,
    matrix_path: Path | None = None,
    review_completed: bool = False,
    reviewed_run_id: str | None = None,
) -> bool:
    """Import reviewed public evidence, invoke the requested review, and hand off."""
    if requested_tier == "platinum":
        present(
            "Platinum review remains blocked by the continuous-soak evidence contract."
        )
        return False
    from . import importer

    repo_root = (repo_root or Path(__file__).resolve().parents[2]).resolve()
    matrix_path = (
        matrix_path or (repo_root / "tests/hil/qualification_matrix.json")
    ).resolve()
    try:
        proposal = importer._build_proposal(
            archive_path, matrix_path, repo_root=repo_root
        )
    except HAAPIError as ex:
        present("Import preview failed; no repository files were changed:", ex)
        return False
    if review_completed:
        if reviewed_run_id is not None and proposal.get("run_id") != reviewed_run_id:
            present("The supplied archive does not match the reviewed run.")
            return False
        if not proposal.get("existing_run"):
            present("The supplied archive does not match an already imported run.")
            return False
        try:
            matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
            run = next(
                item
                for revision in matrix["revisions"]
                if revision.get("id") == proposal["revision_id"]
                for item in revision.get("runs", [])
                if item.get("run_id") == proposal["run_id"]
            )
            bronze_claim_assurances = {
                claim: run["bronze_evidence"][claim]["physical_review"]["assurance"]
                for claim in ("identity", "protocol_probe", "fresh_telemetry")
            }
            if any(
                assurance not in {"operator_attested", "independently_reviewed"}
                for assurance in bronze_claim_assurances.values()
            ):
                raise ValueError("invalid Bronze claim review assurance")
        except (OSError, ValueError, KeyError, TypeError, StopIteration) as ex:
            present(
                "Applied review provenance is unavailable; no PR handoff generated:", ex
            )
            return False
    else:
        importer._print_preview(proposal)
        expected_assurance = None
        bronze_claim_assurances = {}
    run_id = proposal["run_id"]
    if not review_completed:
        try:
            accepted = _cli_prompt(
                "Import this verified acquisition evidence? [y/N]: ",
                choices=("y", "yes", "n", "no"),
                default="n",
            ).strip().casefold() in {"y", "yes"}
            if not accepted:
                present("Import declined; no repository files were changed.")
                return False
            branch = _current_feature_branch(repo_root)
            if branch is None:
                present("Cannot import safely from this checkout.")
                _print_import_resume_commands(
                    archive_path,
                    proposal,
                    repo_root=repo_root,
                    matrix_path=matrix_path,
                    requested_tier=requested_tier,
                )
                return False
            if (
                _cli_prompt(
                    "Type APPLY IMPORT to write these exact files: ",
                    choices=("APPLY IMPORT",),
                ).strip()
                != "APPLY IMPORT"
            ):
                present("Import cancelled; no repository files were changed.")
                return False
        except EOFError, KeyboardInterrupt:
            present("Import cancelled; no repository files were changed.")
            return False
        try:
            importer._apply_proposal(proposal)
        except HAAPIError as ex:
            present("Import failed safely:", ex)
            return False

        run_id = proposal["run_id"]
    if not review_completed:
        imported_paths = _review_evidence_paths(matrix_path, run_id)
        if imported_paths is None:
            present("Imported path scope is invalid; no review was started.")
            return False
        if not _review_checkout_safe(repo_root, matrix_path, imported_paths):
            present("Cannot continue review safely because the checkout changed.")
            _print_offline_review_resume(
                matrix_path,
                run_id,
                requested_tier=requested_tier,
                pending_tier="bronze",
                archive_path=archive_path,
            )
            return False
        try:
            present("Choose how this imported run will be reviewed:")
            present("  [1] Operator attestation by the person who performed the run")
            present("  [2] Independent review by a different person")
            choice = _cli_prompt(
                "Review route (default: leave inconclusive): ",
                choices=("1", "2"),
                default="inconclusive",
            ).strip()
            expected_assurance = {
                "1": "operator_attested",
                "2": "independently_reviewed",
            }.get(choice)
        except EOFError, KeyboardInterrupt:
            expected_assurance = None
        if expected_assurance is None:
            present(
                "Evidence remains imported and unqualified; no PR commands were generated."
            )
            _print_offline_review_resume(
                matrix_path,
                run_id,
                requested_tier=requested_tier,
                pending_tier="bronze",
                archive_path=archive_path,
            )
            return False
        if expected_assurance == "independently_reviewed":
            try:
                reviewer_available = (
                    _cli_prompt(
                        "Hand the terminal to a different reviewer, then type REVIEWER READY: ",
                        choices=("REVIEWER READY",),
                    ).strip()
                    == "REVIEWER READY"
                )
            except EOFError, KeyboardInterrupt:
                reviewer_available = False
            if not reviewer_available:
                present(
                    "Evidence remains imported and unqualified; no PR commands were generated."
                )
                _print_offline_review_resume(
                    matrix_path,
                    run_id,
                    requested_tier=requested_tier,
                    pending_tier="bronze",
                    archive_path=archive_path,
                )
                return False
        pending_tier = "bronze"
        try:
            from .review_wizard import interactive_review

            review_tiers = ["bronze"]
            if requested_tier in {"silver", "gold"}:
                review_tiers.append(requested_tier)
            for review_tier in review_tiers:
                pending_tier = review_tier
                if (
                    interactive_review(
                        matrix_path,
                        run_id=run_id,
                        repo_root=repo_root,
                        expected_assurance=expected_assurance,
                        **({} if review_tier == "bronze" else {"tier": review_tier}),
                    )
                    != 0
                ):
                    _print_offline_review_resume(
                        matrix_path,
                        run_id,
                        requested_tier=requested_tier,
                        pending_tier=review_tier,
                        archive_path=archive_path,
                    )
                    return False
        except (HAAPIError, EOFError, KeyboardInterrupt) as ex:
            present("Explicit review did not complete:", ex)
            _print_offline_review_resume(
                matrix_path,
                run_id,
                requested_tier=requested_tier,
                pending_tier=pending_tier,
                archive_path=archive_path,
            )
            return False

    imported_paths = _review_evidence_paths(matrix_path, run_id)
    if imported_paths is None or not _review_checkout_safe(
        repo_root, matrix_path, imported_paths
    ):
        present(
            "Cannot continue review handoff because unrelated checkout files changed."
        )
        present(
            "Review evidence remains applied to its run; inspect the scoped Git status."
        )
        present("  git status --short")
        return False
    try:
        branch_output = run_git_process(
            ["branch", "--show-current"],
            cwd=repo_root,
            text=True,
            check=True,
            timeout=3,
        ).stdout
        topic_branch = branch_output.strip() if isinstance(branch_output, str) else ""
    except OSError, subprocess.SubprocessError:
        topic_branch = ""
    if topic_branch in {"", "devel", "main"}:
        present("Cannot prepare a PR handoff from this checkout.")
        present("  git status --short")
        return False

    try:
        matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    except OSError, UnicodeError, json.JSONDecodeError:
        present("Qualification matrix could not be reloaded; no PR commands generated.")
        return False
    if not isinstance(matrix, dict):
        present("Qualification matrix is malformed; no PR commands generated.")
        return False
    from scripts import validate_hil_qualification as validation

    errors, _ = validation.validate_matrix(
        matrix,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
        repo_root=repo_root,
    )
    if errors:
        present("Schema-v3 validation failed:", "; ".join(errors))
        return False
    from .tiers import evaluate_tiers

    tier_result = evaluate_tiers(matrix, repo_root=repo_root)
    selected = next(
        (
            item
            for item in tier_result["tiers"]
            if item.get("scope", {}).get("revision_id") == proposal["revision_id"]
            and item.get("scope", {}).get("firmware") == proposal["firmware_version"]
            and item.get("scope", {}).get("observed_route") == proposal["route"]
        ),
        None,
    )
    tier_rank = {"unqualified": 0, "bronze": 1, "silver": 2, "gold": 3, "platinum": 4}
    isolated_summary = _isolated_run_summary(
        matrix,
        revision_id=proposal["revision_id"],
        firmware=proposal["firmware_version"],
        route=proposal["route"],
        run_id=run_id,
        repo_root=repo_root,
    )
    assurance_by_tier = (
        isolated_summary.get("assurance", {}) if isolated_summary else {}
    )
    attained_tier = (
        isolated_summary.get("tier", "unqualified")
        if isolated_summary
        else "unqualified"
    )
    attained_assurance = (
        assurance_by_tier.get(attained_tier)
        if isinstance(assurance_by_tier, dict)
        else None
    )
    requested_assurance = (
        assurance_by_tier.get(requested_tier)
        if isinstance(assurance_by_tier, dict)
        else None
    )
    bronze_assurance = (
        assurance_by_tier.get("bronze") if isinstance(assurance_by_tier, dict) else None
    )
    if review_completed:
        expected_assurance = requested_assurance
        if expected_assurance not in {
            "operator_attested",
            "independently_reviewed",
            "mixed",
        }:
            expected_assurance = None
        if bronze_assurance not in {
            "operator_attested",
            "independently_reviewed",
            "mixed",
        }:
            bronze_assurance = None
    assurance_mismatch = (
        not review_completed and requested_assurance != expected_assurance
    )
    present(
        "POST-REVIEW QUALIFICATION: "
        f"attained {attained_tier}; "
        f"assurance {attained_assurance or 'unknown'}; "
        f"scope {proposal['revision_id']} / {proposal['firmware_version']} / {proposal['route']}"
    )
    present(
        "  Review basis: schema-v3 matrix evaluation isolated to imported run "
        f"{run_id}; requested {requested_tier} assurance "
        f"{requested_assurance or 'unknown'}."
    )
    if isolated_summary is not None:
        for reason in isolated_summary.get("unmet_requirements", []):
            present("  Missing condition:", reason)
    raw_tier_key = isolated_summary.get("tier") if isolated_summary else None
    isolated_tier_key = raw_tier_key if isinstance(raw_tier_key, str) else ""
    if (
        selected is None
        or isolated_summary is None
        or expected_assurance is None
        or assurance_mismatch
        or tier_rank.get(isolated_tier_key, 0) < tier_rank.get(requested_tier, 99)
    ):
        present(
            f"Requested {requested_tier.title()} with {expected_assurance} assurance was not attained by this run; no PR commands generated."
        )
        if isolated_summary is not None:
            for reason in isolated_summary.get("unmet_requirements", []):
                present("  -", reason)
        present("After addressing the missing evidence, review this imported run with:")
        present(
            "  "
            + _review_resume_command(
                matrix_path, run_id, requested_tier, archive_path=archive_path
            )
        )
        return False
    # The scope evaluator can retain results from older runs. A new onboarding
    # handoff must qualify from this exact acquisition and its own review.
    raw_isolated_tier = isolated_summary.get("tier", "unqualified")
    isolated_tier = (
        raw_isolated_tier if isinstance(raw_isolated_tier, str) else "unqualified"
    )
    if tier_rank.get(isolated_tier, 0) < tier_rank.get(requested_tier, 99):
        present(
            f"This imported run alone reaches {isolated_tier.title()} with "
            f"{attained_assurance or 'unknown'} assurance, below the requested "
            f"{requested_tier.title()} / {expected_assurance} result; earlier scope evidence "
            "cannot complete it. No PR commands generated."
        )
        return False
    stage_paths = _verified_review_stage_paths(
        matrix,
        matrix_path,
        repo_root,
        revision_id=proposal["revision_id"],
        run_id=run_id,
        tier=requested_tier,
    )
    if stage_paths is None:
        present(
            f"This imported run lacks complete, applied {requested_tier.title()} "
            "review evidence or verified public artifacts; no PR commands were generated."
        )
        present("To resume the offline review, run:")
        present(
            "  "
            + _review_resume_command(
                matrix_path, run_id, requested_tier, archive_path=archive_path
            )
        )
        return False
    from scripts.pr_body import render_pr_body

    model = proposal["model"]
    hardware = proposal["hardware_version"]
    firmware = proposal["firmware_version"]
    route = proposal["route"]
    try:
        _, public_members, _ = importer._load_archive(archive_path)
        bronze_evidence = json.loads(public_members["tier-bronze-read-only.json"])
        sampled = [
            datetime.fromisoformat(item["sampled_at_utc"].replace("Z", "+00:00"))
            for item in bronze_evidence["samples"]
            if isinstance(item, dict) and isinstance(item.get("sampled_at_utc"), str)
        ]
        sample_interval = (
            f"{(max(sampled) - min(sampled)).total_seconds():g} seconds"
            if len(sampled) >= 2
            else "not explicitly recorded"
        )
        physical_observation = bronze_evidence.get("physical_observation", "unknown")
        capture_id = bronze_evidence.get("protocol_capture_id")
        request_seq = bronze_evidence.get("protocol_status_request_seq")
        write_ok_seq = bronze_evidence.get("protocol_status_write_ok_seq")
        decoded_seq = bronze_evidence.get("protocol_decoded_response_seq")
        session_generation = bronze_evidence.get("protocol_session_generation")
        public_events = [
            json.loads(line)
            for line in public_members["events.jsonl"].decode("utf-8").splitlines()
            if line
        ]
        public_frames = [
            json.loads(line)
            for line in public_members["frames.jsonl"].decode("utf-8").splitlines()
            if line
        ]
        status_request = any(
            frame.get("capture_id") == capture_id
            and frame.get("direction") == "tx"
            and frame.get("command_type") == "status_request"
            and frame.get("frame_validation") == "validated_tx"
            and frame.get("seq") == request_seq
            and frame.get("session_generation") == session_generation
            for frame in public_frames
        )
        write_ack = any(
            event.get("capture_id") == capture_id
            and event.get("event") == "write_ok"
            and event.get("seq") == write_ok_seq
            and event.get("session_generation") == session_generation
            for event in public_events
        )
        decoded_status = any(
            event.get("capture_id") == capture_id
            and event.get("event") == "status_data_decoded"
            and event.get("seq") == decoded_seq
            and event.get("session_generation") == session_generation
            for event in public_events
        )
        protocol_behavior_verified = (
            bronze_evidence.get("protocol_probe") == "verified"
            and isinstance(capture_id, str)
            and bool(capture_id)
            and type(session_generation) is int
            and status_request
            and write_ack
            and decoded_status
        )
        from .evidence import _bronze_samples_fresh

        freshness = bronze_evidence.get("status_freshness")
        freshness_event = next(
            (
                event
                for event in public_events
                if isinstance(freshness, dict)
                and event.get("capture_id") == freshness.get("capture_id")
                and event.get("seq") == freshness.get("decoded_response_seq")
            ),
            None,
        )

        fresh_samples_verified = _bronze_samples_fresh(
            bronze_evidence["samples"],
            status_evidence=freshness,
            status_event=freshness_event,
            allow_missing_source=True,
        )
    except (
        HAAPIError,
        KeyError,
        TypeError,
        ValueError,
        UnicodeError,
        json.JSONDecodeError,
    ):
        sample_interval = "not available in the verified public archive"
        physical_observation = "unknown"
        protocol_behavior_verified = False
        fresh_samples_verified = False
    selected_run = next(
        (
            run
            for revision in matrix.get("revisions", [])
            if isinstance(revision, dict)
            for run in revision.get("runs", [])
            if isinstance(run, dict) and run.get("run_id") == run_id
        ),
        None,
    )
    reviewed_claims = (
        selected_run.get("bronze_evidence", {})
        if isinstance(selected_run, dict)
        else {}
    )
    reviewed_claims_match_assurance = all(
        isinstance(reviewed_claims.get(claim), dict)
        and reviewed_claims[claim].get("status") == "pass"
        and isinstance(reviewed_claims[claim].get("physical_review"), dict)
        and reviewed_claims[claim].get("physical_review", {}).get("outcome")
        == "confirmed_pass"
        and reviewed_claims[claim].get("physical_review", {}).get("assurance")
        == (
            bronze_claim_assurances.get(claim)
            if review_completed
            else expected_assurance
        )
        for claim in ("identity", "protocol_probe", "fresh_telemetry")
    )
    if not (
        protocol_behavior_verified
        and fresh_samples_verified
        and physical_observation == "plausible"
        and reviewed_claims_match_assurance
    ):
        present(
            "Verified public Bronze behavior or applied review claims are incomplete; "
            "no PR body was generated."
        )
        return False

    # Scope evaluation can be higher because of older runs. State only the
    # highest tier attained by this acquisition under the selected assurance.
    attained_tier = min(
        (isolated_tier, requested_tier),
        key=lambda tier: tier_rank.get(tier, 0),
    ).title()
    assurance_label = {
        "operator_attested": "operator-attested",
        "independently_reviewed": "independently reviewed",
        "mixed": "mixed-assurance",
    }[expected_assurance]
    bronze_assurance_key = bronze_assurance if isinstance(bronze_assurance, str) else ""
    bronze_assurance_label = {
        "operator_attested": "operator-attested",
        "independently_reviewed": "independently reviewed",
        "mixed": "mixed-assurance",
    }.get(
        bronze_assurance_key if review_completed else expected_assurance or "",
        "unknown",
    )
    title = f"test(hil): add {assurance_label} {model} {attained_tier} evidence"
    current_run_prefix = (
        PurePosixPath("tests/hil/fixtures") / proposal["revision_id"] / "runs" / run_id
    ).as_posix() + "/"
    # The git handoff includes every run needed to validate the complete matrix,
    # while this PR's hardware claims must cite only this acquisition's evidence.
    evidence_paths = [
        path for path in stage_paths[1:] if path.startswith(current_run_prefix)
    ]
    current_revision = next(
        (
            item
            for item in matrix.get("revisions", [])
            if isinstance(item, dict) and item.get("id") == proposal["revision_id"]
        ),
        {},
    )
    feature_contracts = current_revision.get("feature_contract", {})
    reviewed_exclusions = (
        sorted(
            f"{feature}: excluded/unverified (safely disabled)"
            for feature, contract in feature_contracts.items()
            if isinstance(contract, dict)
            and contract.get("status") == "excluded"
            and contract.get("safely_disabled") is True
            and isinstance(contract.get("evidence"), list)
            and any(path in evidence_paths for path in contract["evidence"])
        )
        if isinstance(feature_contracts, dict)
        else []
    )
    controls = (
        selected_run.get("write_capabilities", {})
        if isinstance(selected_run, dict)
        else {}
    )
    scenarios = (
        selected_run.get("scenarios", {}) if isinstance(selected_run, dict) else {}
    )
    reviewed_controls = (
        sorted(
            name
            for name, item in controls.items()
            if isinstance(item, dict)
            and item.get("status") == "pass"
            and isinstance(item.get("physical_review"), dict)
        )
        if isinstance(controls, dict)
        else []
    )
    reviewed_scenarios = (
        sorted(
            name
            for name, item in scenarios.items()
            if isinstance(item, dict)
            and item.get("status") == "pass"
            and isinstance(item.get("physical_review"), dict)
        )
        if isinstance(scenarios, dict)
        else []
    )
    presence = (
        selected_run.get("feature_presence", {})
        if isinstance(selected_run, dict)
        else {}
    )
    reviewed_absences = (
        sorted(
            feature
            for feature, item in presence.items()
            if isinstance(item, dict)
            and item.get("status") == "absent"
            and isinstance(item.get("reviewed_by"), str)
            and bool(item.get("evidence"))
            and isinstance(item.get("evidence_sha256"), dict)
        )
        if isinstance(presence, dict)
        else []
    )
    validation_text = (
        f"The imported public archive passed integrity and schema checks. The exact "
        f"run's Bronze identity, protocol, and freshness claims were "
        f"{bronze_assurance_label}; its requested {attained_tier} review evidence "
        f"has {assurance_label} status. Both are applied. The resulting "
        "matrix passed schema-v3 validation and the tier evaluator both in scope "
        "and with this run isolated, so earlier evidence cannot complete this run."
    )
    safety_text = (
        "This PR adds privacy-filtered qualification evidence only. It changes no "
        "protocol implementation, writable flags, BLE timing, or connection behavior. "
        + (
            f"The acquisition performed {assurance_label} control transitions "
            f"({', '.join(reviewed_controls) or 'none'}) and scenarios "
            f"({', '.join(reviewed_scenarios) or 'none'}); reviewed evidence includes "
            f"restoration records and physical absences ({', '.join(reviewed_absences) or 'none'}). "
            f"Safely disabled optional controls excluded/unverified: "
            f"{', '.join(reviewed_exclusions) or 'none'}."
            if requested_tier in {"silver", "gold"}
            else "The evidence contains a read-only status request; no output controls were changed."
        )
        + " Unknown protocol bits and current-session freshness safeguards in the integration are unaffected."
    )
    hardware_text = (
        f"For the exact {model}, hardware {hardware}, firmware {firmware}, and "
        f"observed {route} route, the reviewed public artifacts at "
        f"{', '.join(evidence_paths)} record a validated status-request TX, a write "
        "acknowledgement, and decoded StatusData in the same complete capture and "
        "session generation. The trace validates capture/session identity and the "
        "recorded event sequence; it does not establish that the decoded notification "
        "was causally caused by that request. Two fresh telemetry samples and a "
        "plausible operator observation are present, and the identity, protocol, and "
        f"freshness claims were {bronze_assurance_label} and applied. Telemetry sample "
        f"interval: {sample_interval}. "
        + (
            f"{assurance_label.title()} controls: {', '.join(reviewed_controls) or 'none'}. "
            f"{assurance_label.title()} scenarios: {', '.join(reviewed_scenarios) or 'none'}. "
            f"{assurance_label.title()} physical absences: {', '.join(reviewed_absences) or 'none'}. "
            f"The generated staging command includes only this run's "
            f"{len(stage_paths) - 1} verified public and review artifacts plus the "
            "matrix; previously committed runs remain in branch history and are "
            "not re-staged."
            if requested_tier in {"silver", "gold"}
            else "This evidence does not qualify output writes or other routes, firmware, or hardware revisions."
        )
    )
    checked = {
        "For normal changes, the base branch is `devel` (`main` is release-only). If this PR comes from a fork, confirm the base repository and branch before submitting; GitHub may default to `main`.": True,
        "The PR title uses Conventional Commits syntax, for example `docs: clarify contributor workflow` or `test: cover status freshness timeout boundary`.": True,
        "The related issue, if applicable, is linked, and existing issues and PRs were checked to avoid duplicate work.": False,
        "No protocol write behavior changes.": True,
        "Unknown bits remain preserved.": True,
        "Writes still require fresh state from the current GATT session.": True,
        "Hardware model/revision evidence is attached or linked when required.": True,
        "Documentation and changelog impact addressed.": True,
        "Logs, diagnostics, addresses, serial numbers, and packet captures are sanitized.": True,
        "For non-hotfix work, base branch is `devel`.": True,
        "This change does not require bypassing branch protections on `devel` or `main`.": True,
    }
    body_data = {
        "title": title,
        "issue": (
            "#350 (solo-operator onboarding and reports); #349 (assurance contract); "
            "#227 (qualification plan); #328 (Bronze reviewer); #329 "
            "(higher-tier reviewer); #330 (onboard orchestration)"
        ),
        "summary": (
            f"Add {assurance_label} {attained_tier} qualification evidence for run "
            f"{run_id} on {model}, "
            f"hardware {hardware}, firmware {firmware}, on the observed {route} "
            f"route with `{expected_assurance}` assurance. The linked public evidence paths substantiate the hardware and "
            "revision checklist item for this exact scope. The related qualification "
            "and reviewer issues are linked; check for duplicate issues and PRs before "
            "submitting this generated hardware-evidence PR. "
            "No new production write authorization is requested or granted; "
            f"tested controls: {', '.join(reviewed_controls) or 'none'}; "
            f"safely disabled optional controls excluded/unverified: "
            f"{', '.join(reviewed_exclusions) or 'none'}; "
            f"physical absences: {', '.join(reviewed_absences) or 'none'}. "
            "The exact staging allowlist includes the verified evidence for this "
            "acquisition, so its reviewed matrix remains valid in a clean checkout. "
            "Release tooling owns "
            "CHANGELOG.md; no changelog entry is included. No user-facing strings "
            "changed, so translations are not applicable. The main-source-branch "
            "checklist item applies only to main-target PRs."
        ),
        "safety_impact": safety_text,
        "validation": validation_text,
        "hardware_results": hardware_text,
        "checked": checked,
    }
    body_path = output_dir / "pr.md"
    try:
        body_path.parent.mkdir(parents=True, exist_ok=True)
        body_path.write_text(
            render_pr_body(
                (repo_root / ".github/PULL_REQUEST_TEMPLATE.md").read_text(
                    encoding="utf-8"
                ),
                body_data,
            ),
            encoding="utf-8",
        )
    except (OSError, UnicodeError, ValueError) as ex:
        present("Unable to generate the complete PR body:", ex)
        return False
    present(
        f"REVIEWED TIER: {attained_tier}; ASSURANCE: {expected_assurance} "
        f"({model} / {hardware} / {firmware} / {route})"
    )
    present("READY FOR QUALIFICATION PR. Inspect the staged diff and body first.")
    present("Local PR body:", body_path)
    gh_executable = shutil.which("gh")
    if gh_executable is None:
        present("GitHub CLI is not installed; install gh before opening the PR.")
    else:
        try:
            auth_status = subprocess.run(
                [gh_executable, "auth", "status"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except OSError, subprocess.SubprocessError:
            auth_status = None
        if auth_status is None or auth_status.returncode != 0:
            present(
                "GitHub CLI authentication is unavailable; run `gh auth login` "
                "before opening the PR."
            )
    present("Exact allowlisted Git/gh commands:")
    present("  git status --short")
    present(
        "  "
        + _shell_join(
            [
                "python",
                "scripts/validate_hil_qualification.py",
                "--matrix",
                matrix_path,
            ]
        )
    )
    present(
        "  "
        + _shell_join(["python", "-m", "scripts.hil", "tiers", "--matrix", matrix_path])
    )
    present("  pre-commit run --all-files")
    present("  git add " + _shell_join(stage_paths))
    present("  git diff --cached --check")
    present("  git diff --cached")
    present("  git diff --cached --stat")
    present("  git commit -S -m " + _shell_quote(title))
    present("  git verify-commit HEAD")
    present("  git push -u origin " + _shell_quote(topic_branch))
    present(
        "  gh pr create --repo dedalodaelus/home-assistant-allpowers-ble "
        "--base devel --head "
        + _shell_quote(topic_branch)
        + " --title "
        + _shell_quote(title)
        + " --body-file "
        + _shell_quote(body_path)
    )
    present("Do not stage private HIL results, ZIP archives, tokens, or raw traces.")
    present("After pushing, confirm GitHub shows the commit signature as Verified.")
    return True


def main(
    argv: list[str] | None = None,
    *,
    repo_root: Path | None = None,
    interaction: InteractionAdapter | None = None,
) -> int:
    """Parse and execute, with transport details never printed on failure."""
    args = make_parser().parse_args(argv)
    with use_interaction(interaction):
        try:
            return (
                execute(args)
                if repo_root is None
                else execute(args, repo_root=repo_root)
            )
        except (HAAPIError, KeyboardInterrupt, EOFError) as ex:
            if isinstance(ex, HAAPIError):
                present(f"HIL preflight failed: {ex}", file=sys.stderr)
            else:
                present("HIL preflight interrupted", file=sys.stderr)
            return 2


if __name__ == "__main__":
    raise SystemExit(main())
