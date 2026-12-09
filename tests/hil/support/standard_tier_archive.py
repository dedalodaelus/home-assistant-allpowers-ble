"""Build shared standard-tier evidence archives for review tests.

This cohesive builder keeps each scenario's run, session, route, trace, and
transaction evidence correlated for the real export and review pipeline.
"""

from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, cast
from scripts.hil.api import ReadOnlyRefreshButton
from scripts.hil.evidence import export_archive
from scripts.hil.storage import write_run, write_scenario_progress
from scripts.hil.trace import _save_private_trace
from tests.hil.support.archives import _captured_archive


def _tier_archive_action_builders(
    route: str,
    generation: int,
    trace_metadata_route: str | None,
    correlate_transaction: Any,
    source_root: Path,
    environment: dict[str, Any],
    execution: dict[str, Any],
    run_id: str,
    device: dict[str, Any],
    parent_private: Path,
) -> tuple[Any, Any, Any]:
    from scripts.hil.cli import _reviewable_tier_step_artifact

    action_counter = 0

    def feature_frame(feature: str, state: Any) -> bytes:
        if feature in {"ac_output", "dc_output", "light_output"}:
            mask = {"ac_output": 0x02, "dc_output": 0x01, "light_output": 0x20}[feature]
            frame = bytearray.fromhex("a56500b10101000000")
            frame[7] = mask if state == "on" else 0
        else:
            frame = bytearray.fromhex("a56500b1010202000100")
            # Match the production encoder: unrelated reserved flags survive
            # every settings update and remain part of the checksummed frame.
            frame[7] = 0xA0
            if feature == "eco_mode":
                frame[7] |= 1 if state is True or state == "on" else 0
            elif feature == "work_mode":
                frame[7] |= {"mute": 0, "standard": 1, "fast": 2}.get(state, state) << 1
            elif feature == "car_charger":
                frame[7] |= 0x10 if state is True or state == "on" else 0
            elif feature == "eco_timeout":
                frame[8] = {
                    "one_hour": 1,
                    "two_hours": 2,
                    "four_hours": 4,
                    "six_hours": 6,
                }.get(state, state)
        checksum = 0
        for byte in frame[:-1]:
            checksum ^= byte
        frame[-1] = checksum
        return bytes(frame)

    def add_action(
        child_private: Path,
        child_id: str,
        scenario_id: str,
        feature: str,
        target: Any,
    ) -> dict[str, Any]:
        nonlocal action_counter
        action_counter += 1
        transaction_id = f"synthetic-tier-action-{action_counter}"
        stamp = f"2026-11-09T12:00:{action_counter:02d}+00:00"
        common = {
            "schema_version": 2,
            "run_id": child_id,
            "scenario_id": scenario_id,
            "layer": "gatt_api",
            "session_generation": generation,
            "observed_route": route,
        }
        route_event = {
            **common,
            "seq": 1,
            "utc": stamp,
            "elapsed_ms": 0.0,
            "event": "route_observed",
            **(
                {
                    "backend_kind": "bluez",
                    "evidence": "bluez_device_path",
                    "adapter_id": "hci0",
                }
                if route == "local_adapter"
                else {
                    "backend_kind": "esphome",
                    "evidence": "esphome_scanner_binding",
                    "proxy_id": "synthetic-proxy-id",
                }
            ),
        }
        write_event = {
            **common,
            "seq": 2,
            "utc": stamp,
            "elapsed_ms": 100.0,
            "event": "write_attempt",
            "transaction_kind": (
                "output"
                if feature in {"ac_output", "dc_output", "light_output"}
                else "settings"
            ),
            "transaction_id": transaction_id,
        }
        submitted_event = {
            **common,
            "seq": 3,
            "utc": stamp,
            "elapsed_ms": 200.0,
            "event": "transaction_submitted",
            "transaction_kind": write_event["transaction_kind"],
            "transaction_id": transaction_id,
        }
        confirmed_event = {
            **common,
            "seq": 4,
            "utc": stamp,
            "elapsed_ms": 300.0,
            "event": "transaction_confirmed",
            "transaction_kind": write_event["transaction_kind"],
            "transaction_id": transaction_id,
            "reason": "matching_validated_telemetry",
        }
        frame = {
            **write_event,
            "direction": "tx",
            "command_type": (
                "output_control"
                if feature in {"ac_output", "dc_output", "light_output"}
                else "settings_control"
            ),
            "frame_validation": "validated_tx",
            "hex": feature_frame(feature, target).hex(),
        }
        events = [route_event, write_event, submitted_event, confirmed_event]
        trace = {
            "schema_version": 2,
            "capture_scope": "runtime_entry",
            "capture_id": f"synthetic-{child_id}-{action_counter}",
            "run_id": child_id,
            "scenario_id": scenario_id,
            "requested_route": route,
            "capture_layer": "gatt_api_not_rf",
            "private_raw_bytes": True,
            "has_gatt_frames": True,
            "closed": True,
            "expired": False,
            "termination_reason": "requested_stop",
            "qualification_allowed": False,
            "observed_route": trace_metadata_route or route,
            "complete": True,
            "dropped_events": 0,
            "dropped_frames": 0,
            "event_count": len(events),
            "frame_count": 1,
            "events": events,
            "frames": [frame],
            "route_observations": [
                {
                    "session_generation": generation,
                    "seq": 1,
                    "utc": stamp,
                    "elapsed_ms": 0.0,
                    "observed_route": route,
                    **(
                        {
                            "backend_kind": "bluez",
                            "evidence": "bluez_device_path",
                            "adapter_id": "hci0",
                        }
                        if route == "local_adapter"
                        else {
                            "backend_kind": "esphome",
                            "evidence": "esphome_scanner_binding",
                            "proxy_id": "synthetic-proxy-id",
                        }
                    ),
                }
            ],
        }
        trace_name = f"traces/action_{action_counter}"
        trace_dir = child_private / trace_name
        trace_dir.mkdir(parents=True)
        _save_private_trace(trace_dir, trace)
        transaction = correlate_transaction(
            trace,
            expected_generation=generation,
            kind=cast(str, write_event["transaction_kind"]),
        )
        assert transaction is not None
        return {
            "target": "light" if feature == "light_output" else feature,
            "outcome": "pass",
            "trace": trace_name,
            "session_generation": generation,
            "route": route,
            "transaction": transaction,
            "physical_outcome": "yes",
            "step_id": f"action_{action_counter}",
        }

    def add_feature_step(
        step_id: str,
        scenario_id: str,
        feature: str,
        actions: list[tuple[Any, Any, Any]],
    ) -> None:
        child_id = f"{len(execution['steps']) + 1:016x}"
        child_private = write_run(
            source_root,
            f"tier_{child_id}",
            environment,
            {
                "run_id": child_id,
                "parent_tier_run_id": run_id,
                "tier_step_id": step_id,
                "requested_route": route,
                "device": device,
            },
        )
        checkpoint_rows = []
        scenario_step_ids = {
            "output_ac_cycle": [
                "ac_on",
                "ac_off",
                "ac_on_second_cycle",
                "ac_final_restore",
            ],
            "output_dc_cycle": [
                "dc_on",
                "dc_off",
                "dc_on_second_cycle",
                "dc_final_restore",
            ],
            "output_light_cycle": [
                "light_on",
                "light_off",
                "light_on_second_cycle",
                "light_final_restore",
            ],
            "settings_eco_mode": ["eco_mode_on"],
            "settings_work_mode": ["work_mode_standard"],
            "settings_eco_timeout": ["eco_timeout_two_hours"],
            "output_car_charger_cycle": ["car_charger_on", "car_charger_off"],
        }
        for action_index, (before, target, after) in enumerate(actions):
            row = add_action(child_private, child_id, scenario_id, feature, target)
            row.update(pre_state=before, expected=target, post_state=after)
            row["step_id"] = scenario_step_ids[scenario_id][
                min(action_index, len(scenario_step_ids[scenario_id]) - 1)
            ]
            checkpoint_rows.append(row)
        write_scenario_progress(
            child_private,
            child_id,
            scenario_id,
            "a" * 64,
            checkpoint_rows,
        )
        review_artifact = _reviewable_tier_step_artifact(
            parent_private=parent_private,
            child_private=child_private,
            step_id=step_id,
            feature=feature,
            checkpoint_rows=checkpoint_rows,
        )
        assert review_artifact is not None
        review_name = f"tier-{step_id}.json"
        (parent_private / review_name).write_text(
            json.dumps(review_artifact, sort_keys=True), encoding="utf-8"
        )
        machine_evidence = []
        for relative in [
            "checkpoint.json",
            *(f"{row['trace']}/trace.json" for row in checkpoint_rows),
        ]:
            source = child_private / relative
            machine_evidence.append(
                {
                    "path": f"../../tier_{child_id}/private/{relative}",
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                }
            )
        review_path = parent_private / review_name
        machine_evidence.append(
            {
                "path": review_name,
                "sha256": hashlib.sha256(review_path.read_bytes()).hexdigest(),
            }
        )
        execution["steps"].append(
            {
                "step_id": step_id,
                "scenario_id": scenario_id,
                "outcome": "pass",
                "observed_routes": [route],
                "human_review": "pending",
                "authorization_context": "production",
                "authorization_context_source": "runtime_production_authorized",
                "machine_evidence": machine_evidence,
                "evidence_run": f"../../tier_{child_id}/private",
            }
        )

    return feature_frame, add_action, add_feature_step


def _standard_tier_suite_archive(
    path: Path,
    *,
    route: str = "local_adapter",
    trace_metadata_route: str | None = None,
    reconnect_route: str | None = None,
    run_id: str = "abcdef0123456789",
    started_at: str = "2026-11-09T12:00:00+00:00",
) -> Path:
    """Export schema-realistic Bronze, Silver, Gold, and reconnect fixtures."""
    from scripts.hil.runner import correlate_transaction

    if reconnect_route is None:
        reconnect_route = route
    source_root = path / "source"
    archive = _captured_archive(
        source_root,
        route,
        "1.1",
        run_id,
        bronze_reviewable=True,
        started_at=started_at,
    )
    del archive
    parent_root = source_root / f"run-{run_id}"
    parent_private = parent_root / "private"
    environment = json.loads((parent_private / "environment.json").read_text())
    device = {
        "model": "ALLPOWERS R600",
        "hardware_version": "0.3",
        "firmware_version": "1.1",
    }
    execution: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "requested_tier": "gold",
        "execution_tier": "gold",
        "requested_route": route,
        "device": device,
        "build_provenance": {},
        "review_state": "pending",
        "steps": [],
    }
    generation = 7
    feature_frame, add_action, add_feature_step = _tier_archive_action_builders(
        route,
        generation,
        trace_metadata_route,
        correlate_transaction,
        source_root,
        environment,
        execution,
        run_id,
        device,
        parent_private,
    )

    for feature, step_id, scenario_id in (
        ("ac_output", "ac_output_cycle", "output_ac_cycle"),
        ("dc_output", "dc_output_cycle", "output_dc_cycle"),
        ("light_output", "light_output_cycle", "output_light_cycle"),
    ):
        add_feature_step(
            step_id,
            scenario_id,
            feature,
            [
                ("off", "on", "on"),
                ("on", "off", "off"),
                ("off", "on", "on"),
                ("on", "off", "off"),
            ],
        )
    for feature, step_id, scenario_id, initial, target in (
        ("eco_mode", "eco_mode_reversal", "settings_eco_mode", "off", "on"),
        ("work_mode", "work_mode_reversal", "settings_work_mode", "mute", "fast"),
        (
            "eco_timeout",
            "eco_timeout_reversal",
            "settings_eco_timeout",
            "one_hour",
            "four_hours",
        ),
        (
            "car_charger",
            "car_charger_reversal",
            "output_car_charger_cycle",
            "off",
            "on",
        ),
    ):
        add_feature_step(
            step_id,
            scenario_id,
            feature,
            [(initial, target, target), (target, initial, initial)],
        )

    reconnect_id = "0000000000000008"
    reconnect_private = write_run(
        source_root,
        f"tier_{reconnect_id}",
        environment,
        {
            "run_id": reconnect_id,
            "parent_tier_run_id": run_id,
            "tier_step_id": "basic_reconnect",
            "requested_route": route,
            "device": device,
        },
    )
    from unittest.mock import patch

    from custom_components.allpowers_ble.hil.trace import Capture
    from custom_components.allpowers_ble.protocol.codec import encode_status_request
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute
    from scripts.hil import cli as hil_cli
    from scripts.hil.discovery import Device

    class RunnerGeneratedReconnectHA:
        origin = "https://ha.example.test"

        def __init__(self) -> None:
            self.capture: Capture | None = None
            self.capability_calls = 0

        def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
            self.capability_calls += 1
            disconnected = self.capability_calls == 2
            current_generation = (
                generation + 1 if self.capability_calls >= 3 else generation
            )
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": not disconnected,
                "status_fresh": not disconnected,
                "session_generation": current_generation,
                "observed_route": route,
            }

        def request_read_only_refresh(self, button: ReadOnlyRefreshButton) -> None:
            assert button.entity_id == "button.station_refresh"
            assert self.capture is not None
            txid = "runner-generated-status-request"
            self.capture.record(
                "write_attempt",
                frame=encode_status_request(),
                direction="tx",
                session_generation=generation + 1,
                transaction_id=txid,
            )
            self.capture.record(
                "write_ok", session_generation=generation + 1, transaction_id=txid
            )
            self.capture.record(
                "notification_decoded",
                session_generation=generation + 1,
                decoded_packet_types=["StatusData"],
            )

        def websocket(self, commands: list[dict[str, Any]]) -> list[Any]:
            command = commands[0]
            if command["type"].endswith("/start"):
                self.capture = Capture(
                    "entry-safe", "operator", reconnect_id, "recovery_reconnect", route
                )
                self.capture.record(
                    "capture_started", session_generation=generation + 1
                )
                self.capture.observe_route(
                    generation + 1,
                    (
                        ConnectedRoute(
                            "local_adapter",
                            "bluez",
                            "bluez_device_path",
                            adapter_id="hci0",
                        )
                        if reconnect_route == "local_adapter"
                        else ConnectedRoute(
                            "active_proxy",
                            "esphome",
                            "esphome_scanner_binding",
                            proxy_id="synthetic-proxy-id",
                        )
                    ),
                )
                return [
                    {
                        "schema_version": 2,
                        "capture_id": self.capture.capture_id,
                        "ttl_seconds": 120,
                    }
                ]
            if command["type"].endswith("/fetch"):
                assert self.capture is not None
                return [self.capture.snapshot()]
            assert self.capture is not None
            self.capture.stop()
            return [self.capture.snapshot()]

    api_fake = RunnerGeneratedReconnectHA()
    reconnect_device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="1.1",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
        refresh_button=ReadOnlyRefreshButton(
            entity_id="button.station_refresh",
            unique_id="private_station_refresh",
            platform="allpowers_ble",
            device_id="private-device",
            config_entry_id="entry-safe",
        ),
    )
    with (
        patch("builtins.input", side_effect=("1", "1", "1", "1")),
        patch("scripts.hil.cli.sleep", return_value=None),
    ):
        recovery_result = hil_cli._execute_recovery_suite(
            cast(Any, api_fake),
            argparse.Namespace(
                non_interactive=False,
                route=route,
                guided_reconnect_required=True,
            ),
            reconnect_device,
            reconnect_private,
            reconnect_id,
        )
    assert recovery_result == (0 if reconnect_route == route else 2)
    reconnect_checkpoint = json.loads(
        (reconnect_private / "checkpoint.json").read_text(encoding="utf-8")
    )
    recovered_step = next(
        row
        for row in reconnect_checkpoint["steps"]
        if row.get("step_id") == "recovered_session"
    )
    if recovery_result != 0:
        action_step = next(
            row
            for row in reconnect_checkpoint["steps"]
            if row.get("step_id") == "operator_action"
        )
        assert action_step["disconnect_observed"] is True
        assert action_step["operator_confirmed"] is True
        assert recovered_step["outcome"] == "inconclusive"
        assert recovered_step["route"] == reconnect_route
        assert recovered_step["route_verified"] is False
        assert recovered_step["session_generation_after"] != generation
        assert recovered_step["fresh_status_telemetry"] is True
        assert recovered_step["trace_complete"] is True
        assert recovered_step["physical_outcome"] == "yes"
    reconnect_trace = recovered_step["trace"]
    reconnect_evidence = []
    for relative in ("checkpoint.json", f"{reconnect_trace}/trace.json"):
        source = reconnect_private / relative
        reconnect_evidence.append(
            {
                "path": f"../../tier_{reconnect_id}/private/{relative}",
                "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            }
        )
    execution["steps"].append(
        {
            "step_id": "basic_reconnect",
            "scenario_id": "recovery_reconnect",
            "outcome": "pass" if recovery_result == 0 else "inconclusive",
            "observed_routes": [route],
            "human_review": "pending",
            "machine_evidence": reconnect_evidence,
            "evidence_run": f"../../tier_{reconnect_id}/private",
        }
    )
    (parent_private / "tier-execution.json").write_text(
        json.dumps(execution, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return export_archive(parent_root, confirmed=True)
