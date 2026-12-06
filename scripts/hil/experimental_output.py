"""Experimental output execution and state preflight for guided HIL."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import hashlib
from pathlib import Path
from typing import Any

from .api import HAAPIError, HAClient
from .experimental_action import _execute_output_action
from .discovery import Device
from .interaction import present
from .suite_runtime import SuiteServices


def _feature_facts(capabilities: Mapping[str, Any], feature: str) -> dict[str, Any]:
    features = capabilities.get("features")
    facts = features.get(feature) if isinstance(features, dict) else None
    return dict(facts) if isinstance(facts, dict) else {}


def _candidate_output_state(
    capabilities: Mapping[str, Any] | None, feature: str
) -> dict[str, Any]:
    """Read one output state from the fresh, entry-scoped HIL snapshot."""
    snapshot = capabilities if isinstance(capabilities, dict) else {}
    output_states = snapshot.get("output_states")
    features = snapshot.get("features", {})
    facts = features.get(feature, {}) if isinstance(features, dict) else {}
    state = output_states.get(feature) if isinstance(output_states, dict) else None
    ready = bool(
        snapshot.get("schema_version") == 2
        and snapshot.get("verified") is True
        and snapshot.get("identity_conflicted") is False
        and snapshot.get("connected") is True
        and snapshot.get("status_fresh") is True
        and snapshot.get("pending_transaction") is False
        and type(snapshot.get("session_generation")) is int
        and snapshot["session_generation"] >= 1
        and isinstance(facts, dict)
        and facts.get("runtime_ready") is True
        and type(state) is bool
    )
    if not ready:
        return {"available": False, "state": None, "options": []}
    return {
        "available": True,
        "state": "on" if state else "off",
        "options": ["off", "on"],
    }


def _execute_experimental_output_step(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    step_id: str,
    feature: str,
    services: SuiteServices,
) -> dict[str, Any]:
    """Execute one candidate output and its separately authorized restoration."""
    import json

    entry_id = device.config_entry_id
    if entry_id is None or args.non_interactive or device.entry_state != "loaded":
        return {
            "step_id": step_id,
            "outcome": "blocked",
            "reason": "interactive loaded entry required",
        }
    try:
        before_caps = api.hil_capabilities(entry_id)
    except HAAPIError:
        return {
            "step_id": step_id,
            "outcome": "inconclusive",
            "reason": "fresh candidate preflight unavailable",
        }
    before_state = _candidate_output_state(before_caps, feature)
    facts = _feature_facts(before_caps, feature)
    generation = before_caps.get("session_generation")
    initial = before_state.get("state")
    if (
        before_caps.get("verified") is not True
        or before_caps.get("identity_conflicted") is not False
        or before_caps.get("connected") is not True
        or before_caps.get("status_fresh") is not True
        or before_caps.get("pending_transaction") is not False
        or type(generation) is not int
        or not isinstance(facts, dict)
        or facts.get("physical_presence") != "present"
        or facts.get("candidate_hil_eligible") is not True
        or facts.get("production_authorized") is True
        or before_state.get("available") is not True
        or initial not in {"on", "off"}
    ):
        return {
            "step_id": step_id,
            "outcome": "blocked",
            "reason": "candidate capability or state is not eligible",
        }
    target = initial != "on"
    target_name = "on" if target else "off"
    present(
        f"Experimental HIL only: verify a noncritical load is safe; "
        f"{feature} will change to {target_name} and then restore to {initial}."
    )
    try:
        if (
            services.prompt(
                "Type 1 to authorize this single experimental action: ",
                choices=("1",),
            ).strip()
            != "1"
        ):
            return {
                "step_id": step_id,
                "outcome": "skipped",
                "reason": "experimental action denied",
            }
        if (
            services.prompt(
                "Type 1 again to request and execute the single-use backend grant: ",
                choices=("1",),
            ).strip()
            != "1"
        ):
            return {
                "step_id": step_id,
                "outcome": "skipped",
                "reason": "grant execution denied",
            }
    except EOFError, KeyboardInterrupt:
        return {
            "step_id": step_id,
            "outcome": "skipped",
            "reason": "experimental action consent interrupted",
        }
    try:
        current_caps = api.hil_capabilities(entry_id)
    except HAAPIError:
        return {
            "step_id": step_id,
            "outcome": "inconclusive",
            "reason": "pre-write state unavailable; no BLE action sent",
        }
    current_state = _candidate_output_state(current_caps, feature)
    current_facts = _feature_facts(current_caps, feature)
    if (
        current_caps.get("verified") is not True
        or current_caps.get("identity_conflicted") is not False
        or current_caps.get("connected") is not True
        or current_caps.get("status_fresh") is not True
        or current_caps.get("pending_transaction") is not False
        or current_caps.get("session_generation") != generation
        or not isinstance(current_facts, dict)
        or current_facts.get("candidate_hil_eligible") is not True
        or current_state.get("available") is not True
        or current_state.get("state") != initial
    ):
        return {
            "step_id": step_id,
            "outcome": "inconclusive",
            "reason": "same-session pre-write recheck failed; no BLE action sent",
        }

    machine_actions: list[dict[str, Any]] = []
    reason: str | None = None

    try:
        changed = _execute_output_action(
            api,
            services,
            entry_id=entry_id,
            run_id=run_id,
            step_id=step_id,
            feature=feature,
            route=args.route,
            generation=generation,
            output_dir=output_dir,
            machine_actions=machine_actions,
            target_state=target,
        )
    except HAAPIError:
        evidence: dict[str, Any] = {
            "schema_version": 1,
            "step_id": step_id,
            "actions": machine_actions,
            "outcome": "inconclusive",
        }
        outcome = "inconclusive"
        reason = "backend grant denied, expired, or execution unconfirmed; no retry"
    else:
        after_capabilities: dict[str, Any]
        try:
            after_capabilities = dict(api.hil_capabilities(entry_id))
        except HAAPIError:
            after_capabilities = {}
            after_state = {"available": False}
        else:
            after_state = _candidate_output_state(after_capabilities, feature)
        change_readback_confirmed = (
            changed.get("outcome") == "confirmed"
            and changed.get("confirmed") is True
            and changed.get("session_generation") == generation
            and changed.get("route") in {"local_adapter", "active_proxy"}
            and after_capabilities.get("verified") is True
            and after_capabilities.get("identity_conflicted") is False
            and after_capabilities.get("connected") is True
            and after_capabilities.get("status_fresh") is True
            and after_capabilities.get("pending_transaction") is False
            and after_capabilities.get("session_generation") == generation
            and _feature_facts(after_capabilities, feature).get(
                "candidate_hil_eligible"
            )
            is True
            and after_state.get("available") is True
            and after_state.get("state") == target_name
        )
        change_evidence_complete = (
            changed.get("trace_valid") is True
            and changed.get("trace_complete") is True
            and changed.get("trace_route") == changed.get("route")
            and services.route_matches_request(args.route, changed.get("trace_route"))
            and isinstance(changed.get("transaction"), dict)
            and changed["transaction"].get("session_generation") == generation
        )
        if not change_readback_confirmed:
            evidence = {
                "schema_version": 1,
                "step_id": step_id,
                "initial_state": initial,
                "target_state": target_name,
                "actions": machine_actions,
                "readback_state": after_state.get("state"),
                "outcome": "inconclusive",
            }
            outcome = "inconclusive"
            if changed.get("backend_failed"):
                reason = (
                    "backend grant denied, expired, or execution unconfirmed; no retry"
                )
            elif changed.get("trace_error"):
                reason = "GATT trace could not be armed; no write was sent"
            else:
                reason = (
                    "write/readback is ambiguous; no automatic restoration or retry"
                )
        else:
            try:
                physical_change = services.prompt(
                    f"Physical result for {feature}={target_name}: 1=correct, 2=incorrect, 3=unable to observe: ",
                    choices=("1", "2", "3"),
                    default="3",
                ).strip()
            except EOFError, KeyboardInterrupt:
                physical_change = "3"
            try:
                restore_consent = (
                    services.prompt(
                        f"Fresh readback confirms {target_name}. Type 1 to authorize a separate restoration to {initial}: ",
                        choices=("1",),
                    ).strip()
                    == "1"
                )
            except EOFError, KeyboardInterrupt:
                restore_consent = False
            if not restore_consent:
                evidence = {
                    "schema_version": 1,
                    "step_id": step_id,
                    "initial_state": initial,
                    "target_state": target_name,
                    "actions": machine_actions,
                    "physical_change_outcome": {
                        "1": "correct",
                        "2": "incorrect",
                        "3": "unable_to_observe",
                    }.get(physical_change, "unable_to_observe"),
                    "outcome": "inconclusive",
                }
                outcome = "inconclusive"
                reason = "restoration was not authorized; manual inspection required"
            else:
                try:
                    restore_caps = api.hil_capabilities(entry_id)
                    restore_state = _candidate_output_state(restore_caps, feature)
                    if (
                        restore_caps.get("verified") is not True
                        or restore_caps.get("identity_conflicted") is not False
                        or restore_caps.get("connected") is not True
                        or restore_caps.get("status_fresh") is not True
                        or restore_caps.get("pending_transaction") is not False
                        or restore_caps.get("session_generation") != generation
                        or _feature_facts(restore_caps, feature).get(
                            "candidate_hil_eligible"
                        )
                        is not True
                        or restore_state.get("available") is not True
                        or restore_state.get("state") != target_name
                    ):
                        raise HAAPIError("Restoration preflight changed")
                    restored = _execute_output_action(
                        api,
                        services,
                        entry_id=entry_id,
                        run_id=run_id,
                        step_id=step_id,
                        feature=feature,
                        route=args.route,
                        generation=generation,
                        output_dir=output_dir,
                        machine_actions=machine_actions,
                        target_state=initial == "on",
                    )
                    final_caps = api.hil_capabilities(entry_id)
                    final_state = _candidate_output_state(final_caps, feature)
                    restoration_readback_confirmed = (
                        restored.get("outcome") == "confirmed"
                        and restored.get("confirmed") is True
                        and restored.get("session_generation") == generation
                        and restored.get("route") in {"local_adapter", "active_proxy"}
                        and final_caps.get("verified") is True
                        and final_caps.get("identity_conflicted") is False
                        and final_caps.get("connected") is True
                        and final_caps.get("status_fresh") is True
                        and final_caps.get("pending_transaction") is False
                        and final_caps.get("session_generation") == generation
                        and _feature_facts(final_caps, feature).get(
                            "candidate_hil_eligible"
                        )
                        is True
                        and final_state.get("available") is True
                        and final_state.get("state") == initial
                    )
                    restoration_evidence_complete = (
                        restored.get("trace_valid") is True
                        and restored.get("trace_complete") is True
                        and restored.get("trace_route") == restored.get("route")
                        and services.route_matches_request(
                            args.route, restored.get("trace_route")
                        )
                        and isinstance(restored.get("transaction"), dict)
                        and restored["transaction"].get("session_generation")
                        == generation
                    )
                except HAAPIError:
                    restoration_readback_confirmed = False
                    restoration_evidence_complete = False
                    final_state = {"state": None}
                evidence = {
                    "schema_version": 1,
                    "step_id": step_id,
                    "initial_state": initial,
                    "target_state": target_name,
                    "actions": machine_actions,
                    "physical_change_outcome": {
                        "1": "correct",
                        "2": "incorrect",
                        "3": "unable_to_observe",
                    }.get(physical_change, "unable_to_observe"),
                    "restored_state": final_state.get("state"),
                    "outcome": "inconclusive",
                }
                outcome = "inconclusive"
                reason = "restoration lacks confirmed same-session readback"
                if restoration_readback_confirmed:
                    try:
                        physical_restore = services.prompt(
                            "Physical restoration result: 1=original state restored, 2=incorrect, 3=unable to observe: ",
                            choices=("1", "2", "3"),
                            default="3",
                        ).strip()
                    except EOFError, KeyboardInterrupt:
                        physical_restore = "3"
                    evidence["physical_restore_outcome"] = {
                        "1": "correct",
                        "2": "incorrect",
                        "3": "unable_to_observe",
                    }.get(physical_restore, "unable_to_observe")
                    if (
                        evidence["physical_change_outcome"] == "correct"
                        and evidence["physical_restore_outcome"] == "correct"
                    ):
                        if change_evidence_complete and restoration_evidence_complete:
                            evidence["outcome"] = "pass"
                            outcome = "pass"
                            reason = None
                        else:
                            reason = (
                                "physical change and restoration were observed, but "
                                "complete trace-bound transaction evidence is missing"
                            )
    evidence_path = output_dir / f"tier-{step_id}.json"
    evidence_path.write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    evidence_path.chmod(0o600)
    result = {
        "step_id": step_id,
        "outcome": outcome,
        "observed_routes": sorted(
            {
                action["trace_route"]
                for action in machine_actions
                if action.get("trace_valid") is True
                and action.get("trace_complete") is True
                and action.get("trace_route") == action.get("route")
                and action.get("trace_route") in {"local_adapter", "active_proxy"}
                and services.route_matches_request(args.route, action.get("route"))
            }
        ),
        "state_safe_to_continue": (
            not machine_actions
            or (
                len(machine_actions) >= 2
                and evidence.get("restored_state") == initial
                and evidence.get("physical_restore_outcome") == "correct"
            )
        ),
        "machine_evidence": [
            {
                "path": evidence_path.name,
                "sha256": hashlib.sha256(evidence_path.read_bytes()).hexdigest(),
            }
        ],
        "human_review": "pending",
    }
    if reason is not None:
        result["reason"] = reason
    return result
