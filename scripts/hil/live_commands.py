"""Live HIL preflight, read-only collection, and guided command execution."""

from __future__ import annotations

import argparse
from datetime import UTC
import hmac
from pathlib import Path
from typing import Any

from .api import HAAPIError
from .command_runtime import LiveCommandServices
from .interaction import present
from ._cli.live_trace import _selected_trace_entry


def _validate_run_command(
    args: argparse.Namespace, services: LiveCommandServices
) -> int | None:
    """Handle run-only validation and the no-connection paths."""
    if args.command != "run":
        return None
    if args.tier is not None and args.suite not in (None, "read-only"):
        raise HAAPIError("--tier currently accompanies the read-only evidence capture")
    if args.list_suites:
        present("Available HIL suites:")
        for suite in services.suites:
            present(f"  {suite}")
        return 0
    if args.resume is not None and (
        args.suite not in {"recovery", "soak-24h", "stability-short"}
        or args.dry_run
        or args.list_suites
    ):
        raise HAAPIError("This scenario cannot be resumed")
    if args.simulate:
        if args.suite != "transaction-safety" or args.dry_run:
            raise HAAPIError(
                "--simulate is supported only for run --suite transaction-safety"
            )
        from .transaction_safety import execute_transaction_safety_simulation

        return execute_transaction_safety_simulation(args.output_root)
    if args.suite == "transaction-safety":
        raise HAAPIError(
            "Transaction-safety live execution is not enabled; use --simulate "
            "for the offline rehearsal"
        )
    if args.suite == "settings" and args.scenario_id is None:
        raise HAAPIError("Select a settings scenario with --scenario-id")
    if args.scenario_id is not None:
        if args.suite not in {"outputs", "settings"}:
            raise HAAPIError(
                "--scenario-id is currently supported only for outputs and settings"
            )
        if not any(
            item.id == args.scenario_id and item.suite == args.suite
            for item in services.load_scenarios()
        ):
            raise HAAPIError("Unknown selected scenario")
    if args.dry_run:
        return _run_dry_plan(args, services)
    _validate_suite_execution(args)
    return None


def _validate_suite_execution(args: argparse.Namespace) -> None:
    if args.suite not in (
        None,
        "read-only",
        "outputs",
        "settings",
        "recovery",
        "soak-24h",
        "stability-short",
    ):
        raise HAAPIError(
            "This suite is declarative but execution is not implemented yet; use --dry-run"
        )
    if getattr(args, "allow_keepalive_disabled", False) and args.suite != "soak-24h":
        raise HAAPIError("--allow-keepalive-disabled applies only to soak-24h")
    if args.suite in {"outputs", "settings", "recovery"} and args.non_interactive:
        raise HAAPIError(f"The {args.suite} suite requires interactive operation")


def _run_dry_plan(args: argparse.Namespace, services: LiveCommandServices) -> int:
    suite = args.suite or "read-only"
    planned = services.plan_scenarios(suite, non_interactive=args.non_interactive)
    if args.scenario_id is not None:
        planned = tuple(
            item for item in planned if item.scenario.id == args.scenario_id
        )
    if not planned:
        present(
            f"blocked: {suite} — no runnable scenario declarations are available yet"
        )
    for item in planned:
        entry = services.plan_as_dict(item)
        status = "eligible" if entry["eligible"] else "blocked"
        present(f"{status}: {entry['id']} [{entry['suite']}] — {entry['reason']}")
        present("  requested actions:", ", ".join(entry["requested_effects"]))
    return 0


def _run_readiness_doctor(
    api: Any,
    args: argparse.Namespace,
    devices: list[Any],
    services: LiveCommandServices,
) -> int:
    if not devices:
        present(
            "No integration-owned devices found; verify setup and registry permissions"
        )
        return 2
    inspected = (
        [
            services.choose_device(
                devices, args.device, non_interactive=args.non_interactive
            )
        ]
        if args.device
        else devices
    )
    assessments = []
    for device in inspected:
        assessment = services.evaluate_preflight(
            device, services.read_only_sample(api, device)
        )
        assessments.append(assessment)
        checks = assessment["checks"]
        present(
            "Readiness: integration={entry_loaded}; BLE={connected}; "
            "telemetry={telemetry_fresh}; overall={overall}".format(
                **checks, overall=assessment["overall"]
            )
        )
    if all(item["overall"] == "ready" for item in assessments):
        present(
            "Preflight ready at the observed HA snapshot; no HIL qualification granted"
        )
        return 0
    present(
        "Preflight inconclusive or incomplete: check integration setup, "
        "BLE connectivity, and diagnostic telemetry_available (disabled "
        "by default). Read-only run remains available; "
        "no HIL qualification granted."
    )
    return 2


def _build_live_environment(
    args: argparse.Namespace, services: LiveCommandServices
) -> tuple[Any, list[Any], dict[str, Any], dict[str, Any]]:
    url, token = services.credential(args)
    api = services.ha_client(url, token, allow_insecure_http=args.allow_insecure_http)
    config, manifest, devices = services.discovery(api)
    # Optional admin-only scanner identifiers stay inside HAClient; only counts leave.
    get_scanners = getattr(api, "scanner_candidates", None)
    candidates = get_scanners() if callable(get_scanners) else None
    get_fingerprint = getattr(api, "integration_build_fingerprint", None)
    remote_fingerprint = get_fingerprint() if callable(get_fingerprint) else None
    environment = services.build_environment(
        config, manifest, candidates, remote_fingerprint
    )
    present("Home Assistant:", environment["home_assistant"]["version"]["value"])
    installed = environment["integration"]["installed_manifest_version"]["value"]
    present("ALLPOWERS manifest version:", installed or "unknown")
    integration = environment["integration"]
    present("Installed integration build:", integration["build_match"])
    installed_commit = integration["installed_commit"]["value"]
    present(
        "Installed integration commit:",
        installed_commit or integration["verification_reason"],
    )
    services.device_list(devices)
    present(
        "Bluetooth route: not verified by preflight; "
        "use 'trace' for connected-backend attribution"
    )
    present(
        "HA host / adapter / proxy details: unavailable without an authorized collector"
    )
    return api, devices, environment, integration


def _prepare_onboarding(
    args: argparse.Namespace,
    root: Path,
    selected: Any,
    environment: dict[str, Any],
    integration: dict[str, Any],
    services: LiveCommandServices,
) -> bool:
    if not getattr(args, "onboarding", False):
        return True
    present(
        f"Selected {selected.model} (hardware {selected.hardware or 'unknown'}, "
        f"firmware {selected.firmware or 'unknown'})."
    )
    present("Installed integration build:", integration["build_match"])
    present("Connected BLE route: unknown until a connected-backend trace proves it.")
    scanners = environment["home_assistant"]["bluetooth_scanner_candidates"]
    scanner_counts = scanners.get("value") if isinstance(scanners, dict) else None
    if isinstance(scanner_counts, dict):
        inventory = (
            ", ".join(
                f"{kind}: {count}"
                for kind, count in sorted(scanner_counts.items())
                if isinstance(kind, str) and type(count) is int
            )
            or "none reported"
        )
        present("HA scanner candidates (not connected-route proof):", inventory)
    else:
        present("HA scanner candidate inventory: unknown or unavailable")
    present("Runner-host Bluetooth hardware does not identify the remote HA adapter.")
    present("Choose desired tier: 1=Bronze, 2=Silver, 3=Gold, 4=Platinum (blocked).")
    tier_choice = services.prompt(
        "Desired tier: ", choices=("1", "2", "3", "4")
    ).strip()
    tiers = {"1": "bronze", "2": "silver", "3": "gold", "4": "platinum"}
    if tier_choice not in tiers:
        raise HAAPIError("Invalid tier selection")
    requested_tier = tiers[tier_choice]
    present(f"Requested tier: {requested_tier.title()}")
    if requested_tier == "platinum":
        present(
            "Platinum remains blocked: the public evidence contract cannot "
            "verify a scoped, continuous 24-hour soak. No HIL run was started."
        )
        return False
    present(
        "Before acquisition: importing evidence and preparing a PR require a "
        "clean topic branch. You can prepare a separate worktree now:"
    )
    topic_worktree = root.parent / f"{root.name}-hil"
    present("  git fetch origin devel")
    present(
        "  "
        + services.shell_join(
            [
                "git",
                "-C",
                root,
                "worktree",
                "add",
                "-b",
                "hil/device-route-evidence",
                topic_worktree,
                "origin/devel",
            ]
        )
    )
    present(
        "You can also acquire and export here without switching branches or "
        "changing tracked files; the archive can be imported in that worktree. "
        "Repository import and PR handoff require a clean topic branch."
    )
    args.tier = requested_tier
    return True


def _prepare_tier_plan(
    api: Any,
    args: argparse.Namespace,
    selected: Any,
    session: dict[str, Any],
    integration: dict[str, Any],
    services: LiveCommandServices,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool]:
    if not (
        args.command == "run" and (args.suite == "read-only" or args.tier is not None)
    ):
        return None, None, True
    capabilities: dict[str, Any] | None = None
    unavailable_reason = "no unique loaded integration entry found"
    if selected.config_entry_id is not None:
        try:
            capabilities = api.hil_capabilities(selected.config_entry_id)
        except HAAPIError:
            unavailable_reason = "admin capability snapshot unavailable"
    session["runtime_capabilities"] = (
        capabilities
        if capabilities is not None
        else services.unknown(unavailable_reason)
    )
    session["controls"] = services.scenario_controls(api, selected, capabilities)
    if args.tier is None:
        return None, capabilities, True
    from .guided import build_tier_plan

    test_plan = build_tier_plan(
        args.tier,
        capabilities,
        session["controls"],
        observed_route=None,
        build_provenance={
            "checkout_commit": integration.get("runner_checkout_commit", {}).get(
                "value"
            ),
            "installed_commit": integration.get("installed_commit", {}).get("value"),
            "build_match": integration.get("build_match"),
        },
    )
    session["test_plan"] = test_plan
    present(
        f"Guided {args.tier.title()} plan for {test_plan['device']['model']} "
        f"(hardware {test_plan['device']['hardware_revision'] or 'unknown'}, "
        f"firmware {test_plan['device']['firmware_revision'] or 'unknown'})"
    )
    present("Verified route:", test_plan["device"]["verified_route"] or "unknown")
    present("Estimated operator actions:", test_plan["operator_actions_estimate"])
    present(
        "Expected time: varies by applicable steps; physical observations are manual."
    )
    present(
        "Safety: disconnect critical loads, remain present, and authorize "
        "each state change and restoration separately."
    )
    for step in test_plan["steps"]:
        status, reasons = services.pending_plan_status(step)
        reasons = reasons or "ready for the existing guided suite"
        present(f"  {status}: {step['id']} ({step['feature']}) — {reasons}")
    present("Restoration:", test_plan["restoration_plan"])
    if getattr(args, "onboarding", False):
        present(
            "Acquisition is not qualification; reviewed assurance and tier are "
            "computed only after explicit offline review."
        )
        if (
            services.prompt(
                "Type RUN after reviewing the plan to continue: ",
                choices=("RUN",),
            ).strip()
            != "RUN"
        ):
            present("Onboarding cancelled before tests started.")
            return test_plan, capabilities, False
    return test_plan, capabilities, True


def _dispatch_run_suite(
    api: Any,
    args: argparse.Namespace,
    selected: Any,
    environment: dict[str, Any],
    output_dir: Path,
    run_id: str,
    resume_state: dict[str, Any] | None,
    tier_plan: dict[str, Any] | None,
    tier_capabilities: dict[str, Any] | None,
    repo_root: Path,
    services: LiveCommandServices,
) -> int | None:
    if args.command != "run":
        return None
    if tier_plan is not None:
        result = services.execute_tier_suite(
            api,
            args,
            selected,
            environment,
            output_dir,
            run_id,
            tier_plan,
            tier_capabilities,
        )
        if getattr(args, "onboarding", False):
            return services.onboard_export(
                output_dir,
                result,
                requested_tier=tier_plan["requested_tier"],
                device=selected.model,
                route=args.route,
                ha_url=getattr(api, "origin", args.ha_url or ""),
                output_root=args.output_root,
                repo_root=repo_root,
            )
        return result
    if args.suite == "outputs":
        return services.execute_output_suite(
            api, args, selected, environment, output_dir, run_id
        )
    if args.suite == "settings":
        return services.execute_settings_suite(api, args, selected, output_dir, run_id)
    if args.suite == "recovery":
        return services.execute_recovery_suite(
            api, args, selected, output_dir, run_id, resume_state
        )
    if args.suite == "soak-24h":
        result = services.execute_soak_suite(
            api, args, selected, output_dir, run_id, resume_state
        )
        if getattr(args, "onboarding", False):
            resume_command = (
                "python -m scripts.hil run --suite soak-24h --resume "
                f"{services.shell_quote(output_dir)} --ha-url {services.shell_quote(api.origin)}"
            )
            return services.onboard_export(
                output_dir,
                result,
                requested_tier="platinum",
                device=selected.model,
                route=args.route,
                ha_url=getattr(api, "origin", args.ha_url or ""),
                output_root=args.output_root,
                resume_command=resume_command,
                repo_root=repo_root,
            )
        return result
    if args.suite == "stability-short":
        return services.execute_soak_suite(
            api, args, selected, output_dir, run_id, resume_state
        )
    return None


def _run_private_trace(
    api: Any,
    args: argparse.Namespace,
    entry_id: str | None,
    output_dir: Path,
    run_id: str,
    services: LiveCommandServices,
) -> int:
    if entry_id is None:
        raise HAAPIError("Missing HIL config entry")
    start = api.websocket(
        [
            {
                "type": "allpowers_ble/hil/start",
                "entry_id": entry_id,
                "run_id": run_id,
                "scenario_id": args.scenario_id,
                "requested_route": args.route,
            }
        ]
    )[0]
    if (
        not isinstance(start, dict)
        or start.get("schema_version") not in (1, 2)
        or not isinstance(start.get("capture_id"), str)
    ):
        raise HAAPIError("Unexpected HIL capture start response")
    capture_id = start["capture_id"]
    present("Private GATT capture active; no new BLE connection is opened")
    try:
        services.sleep(args.duration)
    finally:
        stop_command = {
            "type": "allpowers_ble/hil/stop",
            "entry_id": entry_id,
            "capture_id": capture_id,
        }
        try:
            result = api.websocket([stop_command])[0]
        except HAAPIError:
            result = api.websocket(
                [
                    {
                        "type": "allpowers_ble/hil/fetch",
                        "entry_id": entry_id,
                        "capture_id": capture_id,
                    }
                ]
            )[0]
    services.validate_trace_result(
        result,
        run_id=run_id,
        scenario_id=args.scenario_id,
        capture_id=capture_id,
        requested_route=args.route,
        expected_version=start["schema_version"],
    )
    services.save_private_trace(output_dir, result)
    present("Private HIL trace saved to:", services.run_root(output_dir))
    present(
        "Capture completeness:", "complete" if result.get("complete") else "incomplete"
    )
    present(f"GATT frames recorded: {result['frame_count']}")
    present(
        f"Dropped events / frames: {result.get('dropped_events')} / "
        f"{result.get('dropped_frames')}"
    )
    present("Capture termination:", result["termination_reason"])
    present(
        "Observed connection route:",
        result["observed_route"],
        "(GATT backend only; physical HIL PASS not permitted)",
    )
    return 0 if result["complete"] and result["frame_count"] else 2


def execute_live_command(
    args: argparse.Namespace,
    root: Path,
    services: LiveCommandServices,
) -> int:
    """Validate and execute a live CLI command using injected dependencies."""
    immediate_result = _validate_run_command(args, services)
    if immediate_result is not None:
        return immediate_result
    resume_state: dict[str, Any] | None = None
    resume_dir: Path | None = None
    if args.command == "run" and args.resume is not None:
        resume_dir, resume_state = services.load_scenario_checkpoint(args.resume)
        expected_scenarios = {
            "recovery": "recovery_reconnect",
            "soak-24h": "soak_24h_observation",
            "stability-short": "short_stability_observation",
        }
        if resume_state["scenario_id"] != expected_scenarios[args.suite]:
            raise HAAPIError("Checkpoint does not belong to the selected scenario")
    api, devices, environment, integration = _build_live_environment(args, services)
    if args.command == "probe-trace":
        return services.execute_probe_trace(api, args, environment)
    if args.command == "doctor":
        return _run_readiness_doctor(api, args, devices, services)

    selected = services.choose_device(
        devices, args.device, non_interactive=args.non_interactive
    )
    repo_root = root
    if not _prepare_onboarding(
        args, root, selected, environment, integration, services
    ):
        return 2
    if resume_state is not None:
        fingerprint = services.device_fingerprint(
            resume_state["run_id"], selected, api.origin, args.route
        )
        if not hmac.compare_digest(fingerprint, resume_state["device_fingerprint"]):
            raise HAAPIError("Selected device does not match the checkpoint")
    entry_id = _selected_trace_entry(api, args, selected)
    run_id = (
        resume_state["run_id"] if resume_state is not None else services.new_run_id()
    )
    sample = services.read_only_sample(api, selected)
    session = services.build_session(
        run_id=run_id,
        requested_route=args.route,
        device=selected,
        environment=environment,
        sample=sample,
    )
    tier_plan, tier_capabilities, continue_run = _prepare_tier_plan(
        api, args, selected, session, integration, services
    )
    if not continue_run:
        return 2
    timestamp = services.datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
    if resume_state is not None:
        if resume_dir is None:
            raise HAAPIError("Missing validated recovery directory")
        output_dir = resume_dir
    else:
        output_dir = services.write_run(
            args.output_root, f"{timestamp}_{run_id}", environment, session
        )
    suite_result = _dispatch_run_suite(
        api,
        args,
        selected,
        environment,
        output_dir,
        run_id,
        resume_state,
        tier_plan,
        tier_capabilities,
        repo_root,
        services,
    )
    if suite_result is not None:
        return suite_result
    if args.command == "trace":
        return _run_private_trace(api, args, entry_id, output_dir, run_id, services)
    present("Read-only preflight saved to:", services.run_root(output_dir))
    present("Read-only readiness:", session["preflight"]["overall"])
    present(
        "Qualification: inconclusive (no GATT trace, physical proof or verified route)"
    )
    return 0
