"""Safely restore an output after incomplete or ambiguous evidence."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .api import HAAPIError, HAClient
from .capabilities import feature_write_authorized
from .discovery import Device
from .interaction import present
from .scenarios import Scenario
from .suite_runtime import SuiteServices


def _observe_restoration_state(
    api: HAClient,
    services: SuiteServices,
    entry_id: str,
    restore_key: str,
    restore_entity: str,
    restore_expected: str,
    restore_freshness_key: str,
    cleanup: dict[str, Any],
) -> tuple[Mapping[str, Any] | None, dict[str, Any]]:
    restore_caps: Mapping[str, Any] | None = None
    restored: dict[str, Any] = {"available": False, "state": None}
    restore_deadline = services.monotonic() + 30
    while services.monotonic() < restore_deadline:
        try:
            restore_caps = api.hil_capabilities(entry_id)
            restored = api.control_state(
                restore_key,
                restore_entity,
            )
        except HAAPIError:
            break
        if (
            restore_caps.get("session_generation") != cleanup.get("session_generation")
            or restore_caps.get("connected") is not True
        ):
            break
        if (
            restore_caps.get(restore_freshness_key) is True
            and restored.get("available") is True
            and restored.get("state") == restore_expected
        ):
            break
        services.sleep(
            min(
                1,
                max(0, restore_deadline - services.monotonic()),
            )
        )
    cleanup.update(
        {
            "cleanup_observed_state": restored.get("state"),
            "cleanup_observed_available": (restored.get("available") is True),
            "cleanup_observed_fresh": (
                restore_caps is not None
                and restore_caps.get(restore_freshness_key) is True
            ),
            "cleanup_observed_generation": (
                restore_caps.get("session_generation")
                if restore_caps is not None
                else None
            ),
            "cleanup_observed_pending_transaction": (
                restore_caps.get("pending_transaction")
                if restore_caps is not None
                else None
            ),
            "cleanup_status": (
                "restoration_observed"
                if cleanup.get("cleanup_service_attempted") is True
                else cleanup.get("cleanup_status")
            ),
        }
    )
    return restore_caps, restored


def _record_restoration_evidence(
    services: SuiteServices,
    args: argparse.Namespace,
    scenario: Scenario,
    output_dir: Path,
    run_id: str,
    entry_id: str,
    restore_capture_id: str,
    restore_trace: dict[str, Any],
    restore_key: str,
    restore_expected: str,
    restore_is_settings: bool,
    restore_freshness_key: str,
    restore_caps: Mapping[str, Any] | None,
    restored: dict[str, Any],
    restore_action_submitted: bool,
    ambiguous_cleanup: bool,
    cleanup: dict[str, Any],
) -> None:
    services.validate_trace_result(
        restore_trace,
        run_id=run_id,
        scenario_id=scenario.id,
        capture_id=restore_capture_id,
        requested_route=args.route,
        expected_version=2,
    )
    trace_name = f"{restore_key}_cleanup"
    trace_dir = output_dir / "traces" / trace_name
    trace_dir.parent.mkdir(mode=0o700, exist_ok=True)
    trace_dir.mkdir(mode=0o700, exist_ok=False)
    services.save_private_trace(trace_dir, restore_trace)
    restore_tx = services.correlate_transaction(
        restore_trace,
        expected_generation=cleanup["session_generation"],
        kind="settings" if restore_is_settings else "output",
    )
    physical_restore = services.prompt(
        f"Restoration physical outcome: 1={restore_expected}, "
        f"2=not {restore_expected}, 3=unable to observe: ",
        choices=("1", "2", "3"),
        default="3",
    ).strip()
    physical_restore_outcome = {
        "1": "yes",
        "2": "no",
        "3": "unable_to_observe",
    }.get(physical_restore)
    cleanup.update(
        {
            "cleanup_trace": f"traces/{trace_name}",
            "cleanup_post_state": restored.get("state"),
            "cleanup_transaction": restore_tx,
            "cleanup_physical_outcome": physical_restore_outcome,
            "cleanup_route": restore_trace.get("observed_route"),
        }
    )
    cleanup["cleanup_outcome"] = services.verdict(
        telemetry_matches=(
            restore_caps is not None
            and restore_caps.get("session_generation")
            == cleanup.get("session_generation")
            and restore_caps.get(restore_freshness_key) is True
            and restore_caps.get("pending_transaction") is False
            and restored.get("available") is True
            and restored.get("state") == restore_expected
        ),
        telemetry_contradictory=(
            restored.get("available") is True
            and restored.get("state") not in {"off", "on"}
        ),
        physical_outcome=physical_restore_outcome,
        route_verified=services.route_matches_request(
            args.route, restore_trace.get("observed_route")
        ),
        trace_complete=restore_trace.get("complete") is True,
        action_submitted=restore_action_submitted,
        transaction_confirmed=restore_tx is not None,
    )
    cleanup["cleanup_status"] = (
        "restoration_confirmed"
        if cleanup["cleanup_outcome"] == "pass"
        else "restoration_inconclusive"
    )
    cleanup["cleanup_reason"] = (
        "restoration evidence collected after ambiguous write; "
        "original scenario remains inconclusive"
        if ambiguous_cleanup
        else "restoration evidence collected after pre-write "
        "trace setup failure; original scenario remains inconclusive"
    )


def _authorize_ambiguous_restoration(
    api: HAClient,
    services: SuiteServices,
    entry_id: str,
    restore_key: str,
    restore_entity: str,
    restore_pre_state: str,
    restore_expected: str,
    restore_freshness_key: str,
    restore_capability_key: str,
    cleanup: dict[str, Any],
    checkpoint: Callable[[], None],
) -> bool:
    cleanup_authorized = False
    cleanup["cleanup_status"] = "checking_live_state_before_authorization"
    checkpoint()
    try:
        offer_caps: Mapping[str, Any] = api.hil_capabilities(entry_id)
        offer_state = api.control_state(restore_key, restore_entity)
        offer_is_safe = (
            offer_caps.get("verified") is True
            and offer_caps.get("identity_conflicted") is False
            and offer_caps.get("connected") is True
            and offer_caps.get(restore_freshness_key) is True
            and offer_caps.get("pending_transaction") is False
            and offer_caps.get("session_generation")
            == cleanup.get("session_generation")
            and feature_write_authorized(
                offer_caps, restore_key, restore_capability_key
            )
            and (
                restore_key != "car_charger"
                or offer_caps.get("capabilities", {}).get("car_charger_enabled") is True
            )
            and offer_state.get("available") is True
            and offer_state.get("state") == restore_pre_state
        )
        if offer_is_safe:
            cleanup["cleanup_status"] = "awaiting_restoration_authorization"
            checkpoint()
            cleanup_authorized = (
                services.prompt(
                    f"Fresh telemetry confirms {restore_key} is "
                    f"{restore_pre_state}. Type 1 to authorize one traced "
                    f"restoration to {restore_expected}: ",
                    choices=("1",),
                ).strip()
                == "1"
            )
            cleanup["cleanup_status"] = (
                "restoration_authorized"
                if cleanup_authorized
                else "restoration_authorization_declined"
            )
        else:
            cleanup["cleanup_reason"] = (
                "fresh same-session state did not prove the expected "
                "intermediate state with no transaction pending"
            )
            cleanup["cleanup_status"] = "manual_inspection_required"
    except HAAPIError:
        cleanup_authorized = False
        cleanup["cleanup_status"] = "manual_inspection_required"
        cleanup["cleanup_reason"] = (
            "fresh same-session state was unavailable before restoration authorization"
        )
    except EOFError, KeyboardInterrupt:
        cleanup_authorized = False
        cleanup["cleanup_status"] = "restoration_authorization_interrupted"
    cleanup["cleanup_authorized"] = cleanup_authorized
    checkpoint()
    return cleanup_authorized


def _restoration_trigger_modes(
    steps: list[dict[str, Any]],
    cleanup: dict[str, Any],
    restore_step_id: Any,
    restore_expected: str,
    restore_pre_state: Any,
) -> tuple[bool, bool]:
    prewrite_cleanup = (
        len(steps) > 1
        and any(step.get("outcome") == "pass" for step in steps[:-1])
        and cleanup.get("step_id") == restore_step_id
        and cleanup.get("authorized") is True
        and cleanup.get("prewrite_trace_failed") is True
        and cleanup.get("service_attempted") is not True
        and restore_pre_state != restore_expected
    )
    ambiguous_cleanup = (
        cleanup.get("step_id") == restore_step_id
        and cleanup.get("authorized") is True
        and cleanup.get("service_attempted") is True
        and cleanup.get("outcome") != "pass"
        and restore_expected in {"on", "off"}
        and restore_pre_state in {"on", "off"}
        and restore_pre_state != restore_expected
    )
    return prewrite_cleanup, ambiguous_cleanup


def _resolve_cleanup_authorization(
    api: HAClient,
    services: SuiteServices,
    entry_id: str,
    restore_key: str,
    restore_entity: str,
    restore_pre_state: str,
    restore_expected: str,
    restore_freshness_key: str,
    restore_capability_key: str,
    cleanup: dict[str, Any],
    checkpoint: Callable[[], None],
    prewrite_cleanup: bool,
    ambiguous_cleanup: bool,
) -> bool:
    if ambiguous_cleanup:
        return _authorize_ambiguous_restoration(
            api,
            services,
            entry_id,
            restore_key,
            restore_entity,
            restore_pre_state,
            restore_expected,
            restore_freshness_key,
            restore_capability_key,
            cleanup,
            checkpoint,
        )
    return prewrite_cleanup


def _restoration_pre_state(cleanup: dict[str, Any], restore_expected: str) -> str:
    restore_pre_state = cleanup.get("post_state")
    if restore_pre_state not in {"on", "off"}:
        restore_pre_state = (
            ("off" if restore_expected == "on" else "on")
            if cleanup.get("service_attempted") is True
            else cleanup.get("pre_state")
        )
    if restore_pre_state not in {"on", "off"}:
        restore_pre_state = "off" if restore_expected == "on" else "on"
    return restore_pre_state


def _attempt_output_restoration(
    api: HAClient,
    args: argparse.Namespace,
    scenario: Scenario,
    output_dir: Path,
    run_id: str,
    services: SuiteServices,
    checkpoint: Callable[[], None],
    cleanup: dict[str, Any],
    restore_key: str,
    restore_entity: str,
    restore_expected: str,
    restore_pre_state: str,
    restore_is_settings: bool,
    restore_freshness_key: str,
    restore_capability_key: str,
    entry_id: str,
    prewrite_cleanup: bool,
    ambiguous_cleanup: bool,
    cleanup_authorized: bool,
) -> None:
    if prewrite_cleanup or (ambiguous_cleanup and cleanup_authorized):
        cleanup.update(
            {
                "cleanup_attempted": True,
                "cleanup_status": "restoration_preflight",
                "cleanup_target": restore_expected,
                "outcome": "inconclusive",
            }
        )
        checkpoint()
        try:
            current_caps: Mapping[str, Any] = api.hil_capabilities(entry_id)
            current_state = api.control_state(restore_key, restore_entity)
            if (
                current_caps.get("verified") is not True
                or current_caps.get("identity_conflicted") is not False
                or current_caps.get("connected") is not True
                or current_caps.get(restore_freshness_key) is not True
                or current_caps.get("pending_transaction") is not False
                or current_caps.get("session_generation")
                != cleanup.get("session_generation")
                or not feature_write_authorized(
                    current_caps, restore_key, restore_capability_key
                )
                or (
                    restore_key == "car_charger"
                    and current_caps.get("capabilities", {}).get("car_charger_enabled")
                    is not True
                )
                or current_state.get("available") is not True
                or current_state.get("state") != restore_pre_state
            ):
                cleanup["cleanup_reason"] = (
                    "fresh same-session telemetry did not prove the "
                    "control state and safe restoration"
                )
            else:
                restore_capture = api.websocket(
                    [
                        {
                            "type": "allpowers_ble/hil/start",
                            "entry_id": entry_id,
                            "run_id": run_id,
                            "scenario_id": scenario.id,
                            "requested_route": args.route,
                        }
                    ]
                )[0]
                if (
                    not isinstance(restore_capture, dict)
                    or restore_capture.get("schema_version") != 2
                    or not isinstance(restore_capture.get("capture_id"), str)
                ):
                    cleanup["cleanup_reason"] = "restoration trace could not be armed"
                else:
                    restore_capture_id = restore_capture["capture_id"]
                    restore_action_submitted = False
                    restore_caps: Mapping[str, Any] | None = None
                    restored: dict[str, Any] = {
                        "available": False,
                        "state": None,
                    }
                    try:
                        write_caps: Mapping[str, Any] = api.hil_capabilities(entry_id)
                        write_state = api.control_state(restore_key, restore_entity)
                        if (
                            write_caps.get("verified") is not True
                            or write_caps.get("identity_conflicted") is not False
                            or write_caps.get("connected") is not True
                            or write_caps.get("pending_transaction") is not False
                            or write_caps.get(restore_freshness_key) is not True
                            or write_caps.get("session_generation")
                            != cleanup.get("session_generation")
                            or not feature_write_authorized(
                                write_caps, restore_key, restore_capability_key
                            )
                            or (
                                restore_key == "car_charger"
                                and write_caps.get("capabilities", {}).get(
                                    "car_charger_enabled"
                                )
                                is not True
                            )
                            or write_state.get("available") is not True
                            or write_state.get("state") != restore_pre_state
                        ):
                            cleanup["cleanup_reason"] = (
                                "live same-session state changed after the "
                                "restoration trace was armed"
                            )
                            cleanup["cleanup_status"] = (
                                "restoration_blocked_at_write_boundary"
                            )
                            raise HAAPIError("Restoration pre-write check failed")
                        cleanup["cleanup_service_attempted"] = True
                        cleanup["cleanup_status"] = "restoration_service_attempted"
                        checkpoint()
                        api.call_control(
                            restore_key,
                            restore_entity,
                            restore_expected,
                        )
                        restore_action_submitted = True
                    except HAAPIError:
                        if cleanup.get("cleanup_service_attempted") is True:
                            cleanup["cleanup_service_call"] = (
                                "unacknowledged; no retry performed"
                            )
                        else:
                            raise
                    finally:
                        restore_caps, restored = _observe_restoration_state(
                            api,
                            services,
                            entry_id,
                            restore_key,
                            restore_entity,
                            restore_expected,
                            restore_freshness_key,
                            cleanup,
                        )
                        checkpoint()
                        restore_trace = api.websocket(
                            [
                                {
                                    "type": "allpowers_ble/hil/stop",
                                    "entry_id": entry_id,
                                    "capture_id": restore_capture_id,
                                }
                            ]
                        )[0]
                    _record_restoration_evidence(
                        services,
                        args,
                        scenario,
                        output_dir,
                        run_id,
                        entry_id,
                        restore_capture_id,
                        restore_trace,
                        restore_key,
                        restore_expected,
                        restore_is_settings,
                        restore_freshness_key,
                        restore_caps,
                        restored,
                        restore_action_submitted,
                        ambiguous_cleanup,
                        cleanup,
                    )
        except HAAPIError, OSError, EOFError, KeyboardInterrupt:
            cleanup.setdefault(
                "cleanup_reason",
                "safe restoration could not be verified; no retry performed",
            )
            cleanup.setdefault("cleanup_status", "restoration_inconclusive")
        checkpoint()


def _restore_output_state(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    scenario: Scenario,
    output_dir: Path,
    run_id: str,
    steps: list[dict[str, Any]],
    entry_id: str,
    services: SuiteServices,
    checkpoint: Callable[[], None],
) -> int | None:
    """Keep the original pre-write and ambiguous-write restoration gates."""
    # Restore after the final cycle action when either tracing failed before
    # the service call, or an ambiguous attempt left fresh telemetry at the
    # known intermediate state. The latter requires a separate authorization.
    if steps:
        cleanup = steps[-1]
        restore_key = cleanup.get("target")
        restore_step_id = cleanup.get("step_id")
        restore_expected = steps[0].get("pre_state")
        if not isinstance(restore_key, str) or not isinstance(restore_expected, str):
            cleanup["cleanup_reason"] = (
                "restoration target or original state is unavailable"
            )
            cleanup["cleanup_status"] = "manual_inspection_required"
            checkpoint()
            present(
                "Output restoration evidence is incomplete; inspect the station manually"
            )
            return 2
        restore_entity = device.control_entities.get(restore_key)
        if restore_entity is None:
            cleanup["cleanup_reason"] = "restoration control entity is unavailable"
            cleanup["cleanup_status"] = "manual_inspection_required"
            checkpoint()
            present(
                "Output restoration control is unavailable; inspect the station manually"
            )
            return 2
        restore_pre_state = _restoration_pre_state(cleanup, restore_expected)
        restore_is_settings = restore_key in {"eco_mode", "car_charger"}
        restore_freshness_key = (
            "settings_fresh" if restore_is_settings else "status_fresh"
        )
        restore_capability_key = (
            "write_settings_controls"
            if restore_is_settings
            else "write_output_controls"
        )
        prewrite_cleanup, ambiguous_cleanup = _restoration_trigger_modes(
            steps, cleanup, restore_step_id, restore_expected, restore_pre_state
        )
        cleanup_authorized = _resolve_cleanup_authorization(
            api,
            services,
            entry_id,
            restore_key,
            restore_entity,
            restore_pre_state,
            restore_expected,
            restore_freshness_key,
            restore_capability_key,
            cleanup,
            checkpoint,
            prewrite_cleanup,
            ambiguous_cleanup,
        )
        _attempt_output_restoration(
            api=api,
            args=args,
            scenario=scenario,
            output_dir=output_dir,
            run_id=run_id,
            services=services,
            checkpoint=checkpoint,
            cleanup=cleanup,
            restore_key=restore_key,
            restore_entity=restore_entity,
            restore_expected=restore_expected,
            restore_pre_state=restore_pre_state,
            restore_is_settings=restore_is_settings,
            restore_freshness_key=restore_freshness_key,
            restore_capability_key=restore_capability_key,
            entry_id=entry_id,
            prewrite_cleanup=prewrite_cleanup,
            ambiguous_cleanup=ambiguous_cleanup,
            cleanup_authorized=cleanup_authorized,
        )
    return None
