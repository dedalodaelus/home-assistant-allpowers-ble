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


def _same_session_output_state(
    capabilities: Mapping[str, Any],
    feature: str,
    generation: Any,
    expected_state: str,
) -> bool:
    state = _candidate_output_state(capabilities, feature)
    return bool(
        capabilities.get("verified") is True
        and capabilities.get("identity_conflicted") is False
        and capabilities.get("connected") is True
        and capabilities.get("status_fresh") is True
        and capabilities.get("pending_transaction") is False
        and capabilities.get("session_generation") == generation
        and _feature_facts(capabilities, feature).get("candidate_hil_eligible") is True
        and state.get("available") is True
        and state.get("state") == expected_state
    )


def _authorize_experimental_output(services: SuiteServices) -> str | None:
    try:
        if (
            services.prompt(
                "Type 1 to authorize this single experimental action: ",
                choices=("1",),
            ).strip()
            != "1"
        ):
            return "experimental action denied"
        if (
            services.prompt(
                "Type 1 again to request and execute the single-use backend grant: ",
                choices=("1",),
            ).strip()
            != "1"
        ):
            return "grant execution denied"
        return None
    except EOFError, KeyboardInterrupt:
        return "experimental action consent interrupted"


def _preflight_experimental_output(
    api: HAClient, entry_id: str, feature: str
) -> tuple[dict[str, Any] | None, str | None]:
    try:
        capabilities = api.hil_capabilities(entry_id)
    except HAAPIError:
        return None, "fresh candidate preflight unavailable"
    state = _candidate_output_state(capabilities, feature)
    facts = _feature_facts(capabilities, feature)
    generation = capabilities.get("session_generation")
    initial = state.get("state")
    eligible = bool(
        capabilities.get("verified") is True
        and capabilities.get("identity_conflicted") is False
        and capabilities.get("connected") is True
        and capabilities.get("status_fresh") is True
        and capabilities.get("pending_transaction") is False
        and type(generation) is int
        and facts.get("physical_presence") == "present"
        and facts.get("candidate_hil_eligible") is True
        and facts.get("production_authorized") is not True
        and state.get("available") is True
        and initial in {"on", "off"}
    )
    if not eligible:
        return None, "candidate capability or state is not eligible"
    return {"generation": generation, "initial": initial}, None


def _request_output_action(
    api: HAClient,
    services: SuiteServices,
    entry_id: str,
    run_id: str,
    step_id: str,
    feature: str,
    route: str,
    generation: int,
    output_dir: Path,
    machine_actions: list[dict[str, Any]],
    target_state: bool,
) -> dict[str, Any] | None:
    try:
        return _execute_output_action(
            api,
            services,
            entry_id=entry_id,
            run_id=run_id,
            step_id=step_id,
            feature=feature,
            route=route,
            generation=generation,
            output_dir=output_dir,
            machine_actions=machine_actions,
            target_state=target_state,
        )
    except HAAPIError:
        return None


def _confirm_physical_change_and_restore(
    services: SuiteServices,
    feature: str,
    target_name: str,
    initial: str,
) -> tuple[str, bool]:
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
    return physical_change, restore_consent


def _restore_output_and_readback(
    api: HAClient,
    args: argparse.Namespace,
    services: SuiteServices,
    entry_id: str,
    run_id: str,
    step_id: str,
    feature: str,
    output_dir: Path,
    machine_actions: list[dict[str, Any]],
    generation: int,
    initial: str,
    target_name: str,
) -> tuple[dict[str, Any] | None, Any, bool, bool]:
    try:
        restore_caps = api.hil_capabilities(entry_id)
        if not _same_session_output_state(
            restore_caps, feature, generation, target_name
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
        state = _candidate_output_state(final_caps, feature)
        readback_confirmed = bool(
            restored.get("outcome") == "confirmed"
            and restored.get("confirmed") is True
            and restored.get("session_generation") == generation
            and restored.get("route") in {"local_adapter", "active_proxy"}
            and _same_session_output_state(final_caps, feature, generation, initial)
        )
        evidence_complete = bool(
            restored.get("trace_valid") is True
            and restored.get("trace_complete") is True
            and restored.get("trace_route") == restored.get("route")
            and services.route_matches_request(args.route, restored.get("trace_route"))
            and isinstance(restored.get("transaction"), dict)
            and restored["transaction"].get("session_generation") == generation
        )
    except HAAPIError:
        return None, {"state": None}, False, False
    return restored, state, readback_confirmed, evidence_complete


def _prepare_experimental_output_step(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    feature: str,
    services: SuiteServices,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    entry_id = device.config_entry_id
    if entry_id is None or args.non_interactive or device.entry_state != "loaded":
        return None, {
            "outcome": "blocked",
            "reason": "interactive loaded entry required",
        }
    preflight, preflight_error = _preflight_experimental_output(api, entry_id, feature)
    if preflight is None:
        return None, {
            "outcome": (
                "inconclusive"
                if preflight_error == "fresh candidate preflight unavailable"
                else "blocked"
            ),
            "reason": preflight_error,
        }
    generation = preflight["generation"]
    initial = preflight["initial"]
    target_name = "off" if initial == "on" else "on"
    present(
        f"Experimental HIL only: verify a noncritical load is safe; "
        f"{feature} will change to {target_name} and then restore to {initial}."
    )
    authorization_error = _authorize_experimental_output(services)
    if authorization_error is not None:
        return None, {"outcome": "skipped", "reason": authorization_error}
    try:
        current_caps = api.hil_capabilities(entry_id)
    except HAAPIError:
        return None, {
            "outcome": "inconclusive",
            "reason": "pre-write state unavailable; no BLE action sent",
        }
    if not _same_session_output_state(current_caps, feature, generation, initial):
        return None, {
            "outcome": "inconclusive",
            "reason": "same-session pre-write recheck failed; no BLE action sent",
        }
    return {
        "entry_id": entry_id,
        "generation": generation,
        "initial": initial,
        "target": initial != "on",
        "target_name": target_name,
    }, None


def _unconfirmed_change_reason(changed: dict[str, Any]) -> str:
    if changed.get("backend_failed"):
        return "backend grant denied, expired, or execution unconfirmed; no retry"
    if changed.get("trace_error"):
        return "GATT trace could not be armed; no write was sent"
    return "write/readback is ambiguous; no automatic restoration or retry"


def _persist_experimental_result(
    args: argparse.Namespace,
    output_dir: Path,
    step_id: str,
    evidence: dict[str, Any],
    outcome: str,
    reason: str | None,
    machine_actions: list[dict[str, Any]],
    initial: str,
    services: SuiteServices,
) -> dict[str, Any]:
    import json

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
    prepared, preparation_error = _prepare_experimental_output_step(
        api, args, device, feature, services
    )
    if preparation_error is not None:
        return {"step_id": step_id, **preparation_error}
    assert prepared is not None
    entry_id = prepared["entry_id"]
    generation = prepared["generation"]
    initial = prepared["initial"]
    target = prepared["target"]
    target_name = prepared["target_name"]

    machine_actions: list[dict[str, Any]] = []
    reason: str | None = None

    changed = _request_output_action(
        api,
        services,
        entry_id,
        run_id,
        step_id,
        feature,
        args.route,
        generation,
        output_dir,
        machine_actions,
        target,
    )
    if changed is None:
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
            and _same_session_output_state(
                after_capabilities, feature, generation, target_name
            )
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
            reason = _unconfirmed_change_reason(changed)
        else:
            physical_change, restore_consent = _confirm_physical_change_and_restore(
                services, feature, target_name, initial
            )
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
                (
                    _restored,
                    final_state,
                    restoration_readback_confirmed,
                    restoration_evidence_complete,
                ) = _restore_output_and_readback(
                    api,
                    args,
                    services,
                    entry_id,
                    run_id,
                    step_id,
                    feature,
                    output_dir,
                    machine_actions,
                    generation,
                    initial,
                    target_name,
                )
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
    return _persist_experimental_result(
        args,
        output_dir,
        step_id,
        evidence,
        outcome,
        reason,
        machine_actions,
        initial,
        services,
    )
