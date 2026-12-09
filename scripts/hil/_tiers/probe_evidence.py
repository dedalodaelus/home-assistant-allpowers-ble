"""Bronze observation validation and tier-plan evidence helpers."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import UTC
import hashlib
import json
from pathlib import Path
from typing import Any

from ..api import HAAPIError, HAClient
from ..discovery import Device
from ..interaction import present
from ..suite_runtime import SuiteServices
from .runtime import BronzeProbeOutcome, TierExecutionServices


def _wait_for_bronze_status_exchange(
    api: HAClient,
    tier_services: TierExecutionServices,
    services: SuiteServices,
    entry_id: str,
    capture_id: str,
    deadline: float,
    maximum_polls: int,
) -> None:
    for poll_index in range(maximum_polls):
        trace_snapshot = api.websocket(
            [
                {
                    "type": "allpowers_ble/hil/fetch",
                    "entry_id": entry_id,
                    "capture_id": capture_id,
                }
            ]
        )[0]
        if (
            not isinstance(trace_snapshot, dict)
            or trace_snapshot.get("capture_id") != capture_id
            or not isinstance(trace_snapshot.get("events"), list)
            or not isinstance(trace_snapshot.get("frames"), list)
        ):
            raise HAAPIError("Invalid Bronze status capture snapshot")
        (
            poll_status_tx,
            poll_write_ok,
            poll_decoded,
            write_failed,
        ) = tier_services.bronze_status_exchange(
            trace_snapshot["events"], trace_snapshot["frames"]
        )
        disconnected = bool(
            poll_status_tx is not None
            and any(
                event.get("event") == "disconnected"
                and event.get("session_generation")
                == poll_status_tx.get("session_generation")
                and event.get("seq", 0) > poll_status_tx.get("seq", 0)
                for event in trace_snapshot["events"]
            )
        )
        if (
            (
                poll_write_ok is not None
                and poll_decoded is not None
                and not write_failed
            )
            or write_failed
            or disconnected
        ):
            break
        remaining = deadline - services.monotonic()
        if poll_index + 1 >= maximum_polls or remaining <= 0:
            break
        services.sleep(min(0.5, remaining))


def _build_refreshed_tier_plan(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    plan: dict[str, Any],
    protocol_probe: dict[str, Any],
    bronze_pass: bool,
    services: SuiteServices,
    tier_services: TierExecutionServices,
) -> tuple[Any, ...]:
    from ..guided import build_tier_plan

    observed_route = (
        protocol_probe.get("route") if protocol_probe.get("outcome") == "pass" else None
    )
    refreshed_capabilities = None
    if device.config_entry_id is not None:
        try:
            refreshed_capabilities = api.hil_capabilities(device.config_entry_id)
        except HAAPIError:
            pass
    refreshed_controls = tier_services.scenario_controls(
        api, device, refreshed_capabilities
    )
    capabilities = refreshed_capabilities
    features = (
        capabilities.get("features", {}) if isinstance(capabilities, dict) else {}
    )
    requested_tier = plan["requested_tier"]
    build_provenance = plan.get("device", {}).get("build_provenance", {})
    inventory_preflight = (
        {}
        if args.non_interactive
        else tier_services.collect_physical_inventory_preflight(
            refreshed_capabilities,
            refreshed_controls,
            prompt=services.prompt,
        )
    )
    refreshed_plan = build_tier_plan(
        requested_tier,
        refreshed_capabilities,
        refreshed_controls,
        observed_route=observed_route,
        build_provenance=build_provenance,
        inventory_preflight=inventory_preflight,
    )
    for refreshed_step in refreshed_plan["steps"]:
        if tier_services.candidate_step_needs_authorization(
            refreshed_step,
            refreshed_capabilities,
            refreshed_controls,
            observed_route,
        ):
            refreshed_step["eligibility"] = "pending_authorization"
            refreshed_step["reasons"] = [
                "candidate needs a fresh, single-use backend HIL grant"
            ]
    present("Updated plan after the Bronze connected-route and capability check:")
    for refreshed_step in refreshed_plan["steps"]:
        status, reasons = tier_services.pending_plan_status(refreshed_step)
        present(
            f"  {status}: {refreshed_step['id']} "
            f"({refreshed_step['feature']}) — "
            f"{reasons or 'ready for the existing guided suite'}"
        )
    output_steps = [
        step
        for step in refreshed_plan["steps"]
        if step.get("action") == "write"
        and step.get("feature") in {"ac_output", "dc_output", "light_output"}
        and step.get("eligibility") in {"eligible", "pending_authorization"}
    ]
    if not bronze_pass:
        output_steps = []
    return (
        observed_route,
        refreshed_capabilities,
        refreshed_controls,
        features,
        requested_tier,
        build_provenance,
        inventory_preflight,
        refreshed_plan,
        output_steps,
    )


def _confirm_refreshed_tier_plan(
    args: argparse.Namespace,
    services: SuiteServices,
    tier_services: TierExecutionServices,
    refreshed_capabilities: Mapping[str, Any] | None,
    refreshed_controls: dict[str, Any],
    observed_route: str | None,
    build_provenance: dict[str, Any],
    inventory_preflight: dict[str, Any],
    refreshed_plan: dict[str, Any],
    output_steps: list[dict[str, Any]],
    requested_tier: str,
    initial_execution_tier: str,
    overall: int,
) -> tuple[dict[str, Any], str, int]:
    from ..guided import build_tier_plan

    execution_tier = initial_execution_tier
    if not output_steps:
        present(
            f"No Silver/Gold output step is currently achievable for "
            f"{requested_tier.title()}; output qualification cannot be claimed."
        )
        try:
            continue_bronze = (
                not args.non_interactive
                and services.prompt(
                    "Type BRONZE to keep only the read-only diagnostics, or press Enter to stop: "
                ).strip()
                == "BRONZE"
            )
        except EOFError, KeyboardInterrupt:
            continue_bronze = False
        if continue_bronze:
            refreshed_plan = build_tier_plan(
                "bronze",
                refreshed_capabilities,
                refreshed_controls,
                observed_route=observed_route,
                build_provenance=build_provenance,
                inventory_preflight=inventory_preflight,
            )
            execution_tier = "bronze"
            present(
                f"Continuing as Bronze diagnostics; requested tier "
                f"remains {requested_tier.title()}. No Silver/Gold evidence is claimed."
            )
        else:
            refreshed_plan = build_tier_plan(
                "bronze",
                refreshed_capabilities,
                refreshed_controls,
                observed_route=observed_route,
                build_provenance=build_provenance,
                inventory_preflight=inventory_preflight,
            )
            execution_tier = "bronze"
            overall = 2
            present(
                "Stopping after the Bronze diagnostics already collected; "
                "no Silver/Gold steps will run."
            )
    else:
        try:
            proceed = (
                not args.non_interactive
                and services.prompt(
                    "Type RUN after reviewing the refreshed plan to authorize proceeding to individually consented steps: "
                ).strip()
                == "RUN"
            )
        except EOFError, KeyboardInterrupt:
            proceed = False
        if not proceed:
            refreshed_plan = build_tier_plan(
                "bronze",
                refreshed_capabilities,
                refreshed_controls,
                observed_route=observed_route,
                build_provenance=build_provenance,
                inventory_preflight=inventory_preflight,
            )
            execution_tier = "bronze"
            overall = 2
            present("Plan not confirmed; stopping after Bronze diagnostics.")
        else:
            present(
                "A pending authorization still requires the backend grant "
                "and a separate consent for every action and restoration."
            )
    refreshed_plan["requested_tier"] = requested_tier
    refreshed_plan["execution_tier"] = execution_tier
    return refreshed_plan, execution_tier, overall


def _persist_refreshed_tier_plan(
    output_dir: Path,
    refreshed_plan: dict[str, Any],
    refreshed_capabilities: Mapping[str, Any] | None,
    refreshed_controls: dict[str, Any],
    plan_steps: list[dict[str, Any]],
) -> dict[str, Any]:
    import json

    session_path = output_dir / "session.json"
    try:
        saved_session = json.loads(session_path.read_text(encoding="utf-8"))
        if isinstance(saved_session, dict):
            saved_session["test_plan"] = refreshed_plan
            saved_session["runtime_capabilities"] = refreshed_capabilities
            saved_session["controls"] = refreshed_controls
            session_path.write_text(
                json.dumps(saved_session, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            session_path.chmod(0o600)
    except OSError, json.JSONDecodeError:
        pass
    features = (
        refreshed_capabilities.get("features", {})
        if isinstance(refreshed_capabilities, dict)
        else {}
    )
    plan_steps[:] = refreshed_plan["steps"]
    return features


def _record_bronze_observation(
    step_id: str,
    first_sample: dict[str, Any],
    first_sampled_at: str,
    second_sample: dict[str, Any],
    second_sampled_at: str,
    status_marker_before: dict[str, Any],
    status_marker_after: dict[str, Any],
    decoded_status_event: dict[str, Any] | None,
    capture_events: list[dict[str, Any]],
    protocol_probe: dict[str, Any],
    services: SuiteServices,
    tier_services: TierExecutionServices,
    output_dir: Path,
    execution: dict[str, Any],
) -> bool:
    from ..evidence import _bronze_samples_fresh

    status_freshness = (
        tier_services.bronze_status_freshness(
            status_marker_before,
            status_marker_after,
            decoded_status_event,
            capture_events,
            capture_id=protocol_probe["capture_id"],
        )
        if protocol_probe.get("outcome") == "pass"
        and isinstance(protocol_probe.get("capture_id"), str)
        else None
    )
    samples = [
        {"sampled_at_utc": first_sampled_at, "telemetry": first_sample},
        {"sampled_at_utc": second_sampled_at, "telemetry": second_sample},
    ]
    samples_valid = _bronze_samples_fresh(
        samples,
        status_evidence=status_freshness,
        status_event=decoded_status_event,
    )
    try:
        physical = services.prompt(
            "Physical plausibility: 1=telemetry matches the attended station, 2=does not match, 3=unable to observe: "
        ).strip()
    except EOFError, KeyboardInterrupt:
        physical = "3"
    sample_hashes = [
        hashlib.sha256(
            json.dumps(item, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        for item in (first_sample, second_sample)
    ]
    bronze_evidence = {
        "schema_version": 1,
        "step_id": step_id,
        "sample_sha256": sample_hashes,
        "samples": [
            {
                "sampled_at_utc": first_sampled_at,
                "telemetry": first_sample,
            },
            {
                "sampled_at_utc": second_sampled_at,
                "telemetry": second_sample,
            },
        ],
        "fresh_verified_samples": bool(samples_valid),
        "status_freshness": status_freshness,
        "protocol_probe": protocol_probe,
        "physical_observation": {
            "1": "plausible",
            "2": "implausible",
            "3": "unable_to_observe",
        }.get(physical, "unable_to_observe"),
    }
    bronze_path = output_dir / "tier-bronze-read-only.json"
    bronze_path.write_text(
        json.dumps(bronze_evidence, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    bronze_path.chmod(0o600)
    bronze_pass = (
        samples_valid and physical == "1" and protocol_probe.get("outcome") == "pass"
    )
    execution["steps"].append(
        {
            "step_id": step_id,
            "outcome": "pass" if bronze_pass else "inconclusive",
            **(
                {
                    "reason": "The read-only refresh button could not be safely "
                    "resolved or invoked. Check that exactly one enabled "
                    "ALLPOWERS Refresh status button is linked to the selected "
                    "device and loaded entry.",
                    "failure_category": protocol_probe["reason"],
                }
                if protocol_probe.get("reason")
                in {"refresh_failed", "refresh_unavailable"}
                else {}
            ),
            "observed_routes": [
                protocol_probe["route"]
                if protocol_probe.get("outcome") == "pass"
                else None
            ],
            "machine_evidence": [
                {
                    "path": bronze_path.name,
                    "sha256": hashlib.sha256(bronze_path.read_bytes()).hexdigest(),
                }
            ],
            "human_review": "pending",
        }
    )
    execution["steps"].append(
        {
            "step_id": "physical_plausibility_observation",
            "outcome": "pass" if bronze_pass else "inconclusive",
            "observed_routes": [
                protocol_probe["route"]
                if protocol_probe.get("outcome") == "pass"
                else None
            ],
            "machine_evidence": [
                {
                    "path": bronze_path.name,
                    "sha256": hashlib.sha256(bronze_path.read_bytes()).hexdigest(),
                }
            ],
            "human_review": "pending",
        }
    )
    return bronze_pass


def _noninteractive_probe_result(
    args: argparse.Namespace,
    execution: dict[str, Any],
    capabilities: Mapping[str, Any] | None,
    features: dict[str, Any],
    runtime_controls: dict[str, Any],
    step_id: str,
) -> BronzeProbeOutcome | None:
    if not args.non_interactive:
        return None
    execution["steps"].append(
        {
            "step_id": step_id,
            "outcome": "inconclusive",
            "reason": "interactive observation is required",
        }
    )
    return BronzeProbeOutcome(
        overall=2,
        capabilities=capabilities,
        features=features,
        runtime_controls=runtime_controls,
    )


def _initial_bronze_sample_state(
    api: HAClient, device: Device, services: SuiteServices
) -> tuple[Any, ...]:
    try:
        first_sample = services.read_only_sample(api, device)
    except HAAPIError:
        first_sample = {}
    first_sampled_at = services.datetime.now(UTC).isoformat()
    return (
        first_sample,
        first_sampled_at,
        {},
        {},
        services.datetime.now(UTC).isoformat(),
        {},
        {"outcome": "inconclusive"},
        None,
        [],
    )
