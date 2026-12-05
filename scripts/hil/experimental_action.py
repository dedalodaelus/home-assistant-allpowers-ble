"""Run one consented output mutation and bind its GATT transaction evidence."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .api import HAAPIError, HAClient
from .suite_runtime import SuiteServices


def _execute_output_action(
    api: HAClient,
    services: SuiteServices,
    *,
    entry_id: str,
    run_id: str,
    step_id: str,
    feature: str,
    route: str,
    generation: int,
    output_dir: Path,
    machine_actions: list[dict[str, Any]],
    target_state: bool,
) -> dict[str, Any]:
    phase = "change" if not machine_actions else "restore"
    scenario_id = {
        "ac_output": "output_ac_cycle",
        "dc_output": "output_dc_cycle",
        "light_output": "output_light_cycle",
    }[feature]
    try:
        started = api.websocket(
            [
                {
                    "type": "allpowers_ble/hil/start",
                    "entry_id": entry_id,
                    "run_id": run_id,
                    "scenario_id": scenario_id,
                    "requested_route": route,
                }
            ]
        )[0]
    except HAAPIError:
        machine_actions.append(
            {
                "outcome": "inconclusive",
                "confirmed": False,
                "trace_error": "capture_start_failed",
                "trace_evidence": [],
            }
        )
        return {
            "outcome": "inconclusive",
            "confirmed": False,
            "trace_error": "capture_start_failed",
        }
    capture_id = started.get("capture_id") if isinstance(started, dict) else None
    if not isinstance(capture_id, str) or started.get("schema_version") != 2:
        machine_actions.append(
            {
                "outcome": "inconclusive",
                "confirmed": False,
                "trace_error": "capture_start_invalid",
                "trace_evidence": [],
            }
        )
        return {
            "outcome": "inconclusive",
            "confirmed": False,
            "trace_error": "capture_start_invalid",
        }
    backend_result: dict[str, Any] | None = None
    backend_failed = False
    try:
        with api.websocket_session() as connection:
            backend_result = connection.experimental_output(
                entry_id,
                feature,
                target_state,
                authorization_confirmed=True,
                execution_confirmed=True,
            )
    except HAAPIError:
        backend_failed = True
    try:
        trace = api.websocket(
            [
                {
                    "type": "allpowers_ble/hil/stop",
                    "entry_id": entry_id,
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
                        "entry_id": entry_id,
                        "capture_id": capture_id,
                    }
                ]
            )[0]
        except HAAPIError:
            trace = None
    transaction = None
    trace_path = None
    trace_valid = False
    if isinstance(trace, dict):
        try:
            services.validate_trace_result(
                trace,
                run_id=run_id,
                scenario_id=scenario_id,
                capture_id=capture_id,
                requested_route=route,
                expected_version=2,
            )
            trace_valid = True
            transaction = services.correlate_transaction(
                trace,
                expected_generation=generation,
                kind="output",
            )
            trace_dir = output_dir / "traces" / f"{step_id}_{phase}"
            trace_dir.parent.mkdir(mode=0o700, exist_ok=True)
            trace_dir.mkdir(mode=0o700, exist_ok=False)
            services.save_private_trace(trace_dir, trace)
            trace_path = str(trace_dir.relative_to(output_dir))
        except HAAPIError, OSError, TypeError, ValueError:
            trace_valid = False
            transaction = None
    trace_evidence = []
    if trace_path is not None:
        for filename in ("trace.json", "events.jsonl", "frames.jsonl"):
            path = output_dir / trace_path / filename
            if path.is_file():
                trace_evidence.append(
                    {
                        "path": f"{trace_path}/{filename}",
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    }
                )
    action_result = backend_result or {
        "outcome": "inconclusive",
        "confirmed": False,
    }
    action_result = {
        **action_result,
        "trace_valid": trace_valid,
        "trace_complete": trace_valid and trace.get("complete") is True,
        "trace_route": trace.get("observed_route") if trace_valid else None,
        "trace_path": trace_path,
        "trace_evidence": trace_evidence,
        "transaction": transaction,
        "backend_failed": backend_failed,
    }
    machine_actions.append(
        {
            "outcome": action_result["outcome"],
            "confirmed": action_result["confirmed"],
            "route": action_result.get("route"),
            "session_generation": action_result.get("session_generation"),
            "trace_route": action_result.get("trace_route"),
            "trace_complete": action_result.get("trace_complete"),
            "trace_valid": action_result.get("trace_valid"),
            "trace_path": action_result.get("trace_path"),
            "trace_evidence": action_result.get("trace_evidence", []),
            "transaction": action_result.get("transaction"),
            "backend_failed": backend_failed,
        }
    )
    return action_result
