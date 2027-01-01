"""One attended and traced settings write with fresh-state checks."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import UTC
from pathlib import Path
from typing import Any
from collections.abc import Callable

from .api import HAAPIError, HAClient
from .capabilities import feature_write_authorized
from .discovery import Device
from .suite_runtime import SuiteServices


SETTINGS_OBSERVATION_TIMEOUT = 61.0


def _finish_unattempted_settings_write(
    row: dict[str, Any],
    services: SuiteServices,
    on_update: Callable[[dict[str, Any]], None],
    reason: str,
) -> dict[str, Any]:
    row["reason"] = reason
    row["ended_utc"] = services.datetime.now(UTC).isoformat()
    on_update(row)
    return row


def _finish_failed_settings_write(
    row: dict[str, Any],
    services: SuiteServices,
    on_update: Callable[[dict[str, Any]], None],
    started: float,
    reason: str,
) -> dict[str, Any]:
    row["reason"] = reason
    row["ended_utc"] = services.datetime.now(UTC).isoformat()
    row["elapsed_seconds"] = round(services.monotonic() - started, 3)
    on_update(row)
    return row


def _observe_settings_target(
    api: HAClient,
    entry_id: str,
    key: str,
    entity_id: str,
    generation: int,
    target: str,
    row: dict[str, Any],
    services: SuiteServices,
) -> tuple[Mapping[str, Any] | None, dict[str, Any]]:
    observed_caps: Mapping[str, Any] | None = None
    post: dict[str, Any] = {"available": False, "state": None, "options": []}
    # The client allows 60 seconds for settings confirmation. Keep observing
    # through that full interval, with one polling interval for boundary slack.
    deadline = services.monotonic() + SETTINGS_OBSERVATION_TIMEOUT
    while services.monotonic() < deadline:
        try:
            observed_caps = api.hil_capabilities(entry_id)
            post = api.control_state(key, entity_id)
        except HAAPIError:
            row["reason"] = "settings telemetry unavailable during observation"
            break
        if (
            observed_caps.get("session_generation") != generation
            or observed_caps.get("connected") is not True
        ):
            row["reason"] = "settings session changed during observation"
            break
        if (
            observed_caps.get("settings_fresh") is True
            and post.get("available") is True
            and post.get("state") == target
        ):
            break
        services.sleep(min(1, max(0, deadline - services.monotonic())))
    return observed_caps, post


def _settings_write_state_is_safe(
    caps: Mapping[str, Any],
    current: Mapping[str, Any],
    key: str,
    expected_pre_state: str,
    generation: int,
    target: str,
    services: SuiteServices,
) -> bool:
    return (
        caps.get("verified") is True
        and caps.get("identity_conflicted") is False
        and caps.get("connected") is True
        and caps.get("status_fresh") is True
        and caps.get("settings_fresh") is True
        and caps.get("pending_transaction") is False
        and caps.get("session_generation") == generation
        and feature_write_authorized(caps, key, "write_settings_controls")
        and current.get("available") is True
        and current.get("state") == expected_pre_state
        and services.control_value_available(key, current, target)
    )


def _finalize_settings_write_row(
    row: dict[str, Any],
    *,
    services: SuiteServices,
    on_update: Callable[[dict[str, Any]], None],
    started: float,
    observed_caps: Mapping[str, Any] | None,
    post: Mapping[str, Any],
    generation: int,
    target: str,
    expected_pre_state: str,
    physical_outcome: str | None,
    route_verified: bool,
    trace: Mapping[str, Any],
    action_submitted: bool,
    transaction: Any,
) -> dict[str, Any]:
    row.update(
        {
            "physical_outcome": physical_outcome,
            "ended_utc": services.datetime.now(UTC).isoformat(),
            "elapsed_seconds": round(services.monotonic() - started, 3),
        }
    )
    row["outcome"] = services.verdict(
        telemetry_matches=(
            observed_caps is not None
            and observed_caps.get("session_generation") == generation
            and observed_caps.get("settings_fresh") is True
            and observed_caps.get("pending_transaction") is False
            and post.get("available") is True
            and post.get("state") == target
        ),
        telemetry_contradictory=post.get("available") is True
        and post.get("state") not in (target, expected_pre_state),
        physical_outcome=physical_outcome,
        route_verified=route_verified,
        trace_complete=trace.get("complete") is True,
        action_submitted=action_submitted,
        transaction_confirmed=transaction is not None,
    )
    on_update(row)
    return row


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
    services: SuiteServices,
) -> dict[str, Any]:
    """Execute one explicitly authorized, traced settings service action."""
    row: dict[str, Any] = {
        "step_id": trace_name,
        "target": key,
        "pre_state": expected_pre_state,
        "expected": target,
        "session_generation": generation,
        "outcome": "inconclusive",
        "started_utc": services.datetime.now(UTC).isoformat(),
    }
    started = services.monotonic()
    on_update(row)
    entry_id = device.config_entry_id
    if entry_id is None:
        return _finish_unattempted_settings_write(
            row,
            services,
            on_update,
            "settings entry is unavailable; service not attempted",
        )
    try:
        caps = api.hil_capabilities(entry_id)
        current = api.control_state(key, entity_id)
    except HAAPIError:
        return _finish_unattempted_settings_write(
            row,
            services,
            on_update,
            "settings preflight unavailable; service not attempted",
        )
    if not _settings_write_state_is_safe(
        caps, current, key, expected_pre_state, generation, target, services
    ):
        return _finish_unattempted_settings_write(
            row, services, on_update, "fresh same-session settings preflight failed"
        )

    capture_id: str | None = None
    trace: dict[str, Any] | None = None
    observed_caps: Mapping[str, Any] | None = None
    post: dict[str, Any] = {"available": False, "state": None, "options": []}
    action_submitted = False
    try:
        capture = api.websocket(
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
            not isinstance(capture, dict)
            or capture.get("schema_version") != 2
            or not isinstance(capture.get("capture_id"), str)
        ):
            return _finish_unattempted_settings_write(
                row, services, on_update, "settings trace start was not validated"
            )
        capture_id = capture["capture_id"]
        write_caps = api.hil_capabilities(entry_id)
        write_state = api.control_state(key, entity_id)
        if not _settings_write_state_is_safe(
            write_caps,
            write_state,
            key,
            expected_pre_state,
            generation,
            target,
            services,
        ):
            return _finish_unattempted_settings_write(
                row,
                services,
                on_update,
                "settings changed after trace start; service not attempted",
            )
        row["service_attempted"] = True
        on_update(row)
        try:
            api.call_control(key, entity_id, target)
            action_submitted = True
            row["service_call"] = "acknowledged"
        except HAAPIError:
            row["service_call"] = "unacknowledged; no retry performed"
        observed_caps, post = _observe_settings_target(
            api,
            entry_id,
            key,
            entity_id,
            generation,
            target,
            row,
            services,
        )
    except HAAPIError, EOFError, KeyboardInterrupt:
        return _finish_failed_settings_write(
            row,
            services,
            on_update,
            started,
            "settings action could not be traced; no service retry",
        )
    finally:
        if capture_id is not None:
            try:
                trace = api.websocket(
                    [
                        {
                            "type": "allpowers_ble/hil/stop",
                            "entry_id": device.config_entry_id,
                            "capture_id": capture_id,
                        }
                    ]
                )[0]
            except HAAPIError:
                try:
                    trace = api.websocket(
                        [
                            {
                                "type": "allpowers_ble/hil/fetch",
                                "entry_id": device.config_entry_id,
                                "capture_id": capture_id,
                            }
                        ]
                    )[0]
                except HAAPIError:
                    trace = None
            if row.get("service_attempted") is True:
                row.update(
                    {
                        "post_state": post.get("state"),
                        "post_state_available": post.get("available") is True,
                        "post_settings_fresh": (
                            observed_caps is not None
                            and observed_caps.get("settings_fresh") is True
                        ),
                        "post_session_generation": (
                            observed_caps.get("session_generation")
                            if observed_caps is not None
                            else None
                        ),
                        "post_pending_transaction": (
                            observed_caps.get("pending_transaction")
                            if observed_caps is not None
                            else None
                        ),
                    }
                )
                on_update(row)

    return _validate_and_record_settings_outcome(
        api=api,
        args=args,
        output_dir=output_dir,
        run_id=run_id,
        scenario=scenario,
        key=key,
        target=target,
        expected_pre_state=expected_pre_state,
        generation=generation,
        trace_name=trace_name,
        row=row,
        trace=trace,
        capture_id=capture_id,
        observed_caps=observed_caps,
        post=post,
        action_submitted=action_submitted,
        started=started,
        on_update=on_update,
        services=services,
    )


def _validate_and_record_settings_outcome(
    api: HAClient,
    args: argparse.Namespace,
    output_dir: Path,
    run_id: str,
    scenario: Any,
    key: str,
    target: str,
    expected_pre_state: str,
    generation: int,
    trace_name: str,
    row: dict[str, Any],
    trace: dict[str, Any] | None,
    capture_id: str | None,
    observed_caps: Mapping[str, Any] | None,
    post: dict[str, Any],
    action_submitted: bool,
    started: float,
    on_update: Callable[[dict[str, Any]], None],
    services: SuiteServices,
) -> dict[str, Any]:
    if not isinstance(trace, dict):
        return _finish_failed_settings_write(
            row,
            services,
            on_update,
            started,
            "settings trace could not be finalized",
        )
    try:
        services.validate_trace_result(
            trace,
            run_id=run_id,
            scenario_id=scenario.id,
            capture_id=capture_id,
            requested_route=args.route,
            expected_version=2,
        )
        trace_dir = output_dir / "traces" / trace_name
        trace_dir.parent.mkdir(mode=0o700, exist_ok=True)
        trace_dir.mkdir(mode=0o700, exist_ok=False)
        services.save_private_trace(trace_dir, trace)
    except HAAPIError, OSError:
        return _finish_failed_settings_write(
            row,
            services,
            on_update,
            started,
            "settings trace could not be validated or saved; no retry",
        )
    transaction = services.correlate_transaction(
        trace, expected_generation=generation, kind="settings"
    )
    row.update(
        {
            "trace": f"traces/{trace_name}",
            "transaction": transaction,
            "post_state": post.get("state"),
            "route": trace.get("observed_route"),
            "causal_limit": "device transaction IDs are unavailable; convergence is not causal proof",
        }
    )
    on_update(row)
    try:
        physical = services.prompt(
            f"Physical outcome for {key}: 1=correct, 2=incorrect, 3=unable to observe: ",
            choices=("1", "2", "3"),
            default="3",
        ).strip()
    except EOFError, KeyboardInterrupt:
        return _finish_failed_settings_write(
            row,
            services,
            on_update,
            started,
            "physical observation interrupted; no service retry",
        )
    physical_outcome = {"1": "yes", "2": "no", "3": "unable_to_observe"}.get(physical)
    route_verified = services.route_matches_request(
        args.route, trace.get("observed_route")
    )
    row.update(
        {
            "trace": f"traces/{trace_name}",
            "transaction": transaction,
            "post_state": post.get("state"),
            "route": trace.get("observed_route"),
            "causal_limit": "device transaction IDs are unavailable; convergence is not causal proof",
        }
    )
    return _finalize_settings_write_row(
        row,
        services=services,
        on_update=on_update,
        started=started,
        observed_caps=observed_caps,
        post=post,
        generation=generation,
        target=target,
        expected_pre_state=expected_pre_state,
        physical_outcome=physical_outcome,
        route_verified=route_verified,
        trace=trace,
        action_submitted=action_submitted,
        transaction=transaction,
    )
