"""Vendor app observation and route stability contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.hil import cli, discovery


@pytest.mark.parametrize("app_answer", ("1", "2", "3"))
def test_vendor_app_result_is_separate_from_machine_observed_ha_stability(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_answer: str
) -> None:
    from types import SimpleNamespace

    class StableHA:
        origin = "https://ha.example.test"

        def __init__(self) -> None:
            self.commands: list[dict[str, Any]] = []
            self.calls = 0

        def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
            self.calls += 1
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4,
            }

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            self.commands.extend(commands)
            if commands[0]["type"].endswith("/start"):
                return [
                    {
                        "schema_version": 2,
                        "capture_id": "stable-capture",
                        "ttl_seconds": 120,
                    }
                ]
            return [
                {
                    "schema_version": 2,
                    "observed_route": "active_proxy",
                    "complete": True,
                    "events": [
                        {
                            "event": "notification_decoded",
                            "session_generation": 4,
                            "decoded_packet_types": ["StatusData"],
                        }
                    ],
                }
            ]

    api_fake = StableHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "vendor-stable"
    output_dir.mkdir(mode=0o700)
    answers = iter(("2", "1", app_answer))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    clock = [100.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)

    result = cli._execute_recovery_suite(
        cast(Any, api_fake),
        cast(Any, SimpleNamespace(non_interactive=False, route="auto")),
        device,
        output_dir,
        "stable-run",
    )

    stored = json.loads((output_dir / "scenarios.json").read_text())
    action = next(
        step for step in stored["steps"] if step["step_id"] == "operator_action"
    )
    observation = stored["steps"][-1]
    assert result == (2 if app_answer == "3" else 0)
    assert (
        action["operator_app_result"]
        == (
            {"1": "could_not_connect", "2": "connected", "3": "unable_or_unwilling"}[
                app_answer
            ]
        )
    )
    assert observation["ha_observation"] == (
        "inconclusive" if app_answer == "3" else "ha_stable"
    )
    assert observation["fresh_status_telemetry"] is True
    assert observation["outcome"] == ("inconclusive" if app_answer == "3" else "pass")


@pytest.mark.parametrize(
    ("status_delay", "trace_disconnect"), ((20, False), (None, False), (20, True))
)
def test_vendor_app_waits_for_fresh_status_with_real_v2_trace_validation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status_delay: int | None,
    trace_disconnect: bool,
) -> None:
    from types import SimpleNamespace

    from custom_components.allpowers_ble.hil.trace import Capture
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute

    class DelayedStatusHA:
        origin = "https://ha.example.test"

        def __init__(self, clock: list[float]) -> None:
            self.clock = clock
            self.capture: Any = None
            self.capture_started_at: float | None = None
            self.status_recorded = False

        def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4,
            }

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            command = commands[0]
            if command["type"].endswith("/start"):
                self.capture = Capture(
                    "entry-safe",
                    "operator",
                    "0123456789abcdef",
                    "recovery_reconnect",
                    "auto",
                )
                self.capture_started_at = self.clock[0]
                self.capture.record("capture_started", session_generation=4)
                self.capture.observe_route(
                    4,
                    ConnectedRoute(
                        "active_proxy",
                        "esphome",
                        "esphome_scanner_binding",
                        proxy_id="private-proxy-id",
                    ),
                )
                if trace_disconnect:
                    self.capture.record("disconnect", session_generation=4)
                return [
                    {
                        "schema_version": 2,
                        "capture_id": self.capture.capture_id,
                        "ttl_seconds": 120,
                    }
                ]

            if command["type"].endswith("/fetch"):
                if (
                    status_delay is not None
                    and not self.status_recorded
                    and self.capture_started_at is not None
                    and self.clock[0] - self.capture_started_at >= status_delay
                ):
                    self.capture.record(
                        "notification_decoded",
                        session_generation=4,
                        decoded_packets=1,
                        decoded_packet_types=["StatusData"],
                        characteristic_uuid="0000fff1-0000-1000-8000-00805f9b34fb",
                        inferred_model_profile="r600",
                        session_hardware_revision="0.3",
                        discarded_frames=0,
                        discarded_bytes=0,
                    )
                    self.status_recorded = True
                return [self.capture.snapshot()]

            self.capture.record("capture_stopped", session_generation=4)
            self.capture.stop()
            return [self.capture.snapshot()]

    clock = [100.0]
    api_fake = DelayedStatusHA(clock)
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / f"delayed-status-{status_delay}"
    output_dir.mkdir(mode=0o700)
    answers = iter(("2", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )

    result = cli._execute_recovery_suite(
        cast(Any, api_fake),
        cast(Any, SimpleNamespace(non_interactive=False, route="auto")),
        device,
        output_dir,
        "0123456789abcdef",
    )

    stored = json.loads((output_dir / "scenarios.json").read_text())
    observation = stored["steps"][-1]
    assert api_fake.capture_started_at is not None
    assert api_fake.clock[0] - api_fake.capture_started_at >= (status_delay or 119)
    evidence_is_complete = status_delay is not None and not trace_disconnect
    assert result == (0 if evidence_is_complete else 2)
    assert observation["trace_complete"] is True
    assert observation["fresh_status_telemetry"] is (status_delay is not None)
    assert observation["ha_observation"] == (
        "ha_stable" if evidence_is_complete else "inconclusive"
    )
    assert observation["outcome"] == (
        "pass" if evidence_is_complete else "inconclusive"
    )


@pytest.mark.parametrize(
    ("observed_route", "complete", "packet_types"),
    (
        ("active_proxy", True, ["SettingsData"]),
        ("unverified", True, ["StatusData"]),
        ("active_proxy", False, ["StatusData"]),
    ),
)
def test_vendor_app_stability_is_inconclusive_without_complete_fresh_route_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    observed_route: str,
    complete: bool,
    packet_types: list[str],
) -> None:
    from types import SimpleNamespace

    class StableWithoutTelemetry:
        origin = "https://ha.example.test"

        def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4,
            }

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            if commands[0]["type"].endswith("/start"):
                return [
                    {"schema_version": 2, "capture_id": "no-status", "ttl_seconds": 120}
                ]
            return [
                {
                    "schema_version": 2,
                    "observed_route": observed_route,
                    "complete": complete,
                    "events": [
                        {
                            "event": "notification_decoded",
                            "session_generation": 4,
                            "decoded_packet_types": packet_types,
                        }
                    ],
                }
            ]

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "vendor-stale"
    output_dir.mkdir(mode=0o700)
    answers = iter(("2", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    clock = [100.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)

    result = cli._execute_recovery_suite(
        cast(Any, StableWithoutTelemetry()),
        cast(Any, SimpleNamespace(non_interactive=False, route="auto")),
        device,
        output_dir,
        "stale-run",
    )
    stored = json.loads((output_dir / "scenarios.json").read_text())
    assert result == 2
    observation = stored["steps"][-1]
    assert observation["operator_app_result"] == "could_not_connect"
    assert observation["outcome"] == "inconclusive"
    assert observation["ha_observation"] == "inconclusive"
    if packet_types == ["SettingsData"]:
        assert observation["fresh_status_telemetry"] is False
    if observed_route == "unverified":
        assert observation["route_verified"] is False
    if not complete:
        assert observation["trace_complete"] is False


def test_vendor_app_observed_disconnect_requires_and_records_new_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    class RecoveredHA:
        origin = "https://ha.example.test"

        def __init__(self) -> None:
            self.snapshots = iter(
                (
                    (True, 3),  # baseline
                    (False, 3),  # observed disconnect
                    (True, 4),  # new session
                )
            )

        def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
            connected, generation = next(self.snapshots)
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": connected,
                "status_fresh": connected,
                "session_generation": generation,
            }

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            if commands[0]["type"].endswith("/start"):
                return [
                    {
                        "schema_version": 2,
                        "capture_id": "recovered-capture",
                        "ttl_seconds": 120,
                    }
                ]
            return [
                {
                    "schema_version": 2,
                    "observed_route": "active_proxy",
                    "complete": True,
                    "events": [
                        {
                            "event": "notification_decoded",
                            "session_generation": 4,
                            "decoded_packet_types": ["StatusData"],
                        }
                    ],
                }
            ]

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "vendor-recovered"
    output_dir.mkdir(mode=0o700)
    answers = iter(("2", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)

    result = cli._execute_recovery_suite(
        cast(Any, RecoveredHA()),
        cast(Any, SimpleNamespace(non_interactive=False, route="auto")),
        device,
        output_dir,
        "recovered-run",
    )
    stored = json.loads((output_dir / "scenarios.json").read_text())
    observation = stored["steps"][-1]
    assert result == 0
    assert observation["disconnect_observed"] is True
    assert observation["ha_observation"] == "ha_recovered"
    assert observation["session_generation_before"] == 3
    assert observation["session_generation_after"] == 4
    assert observation["outcome"] == "pass"


def test_vendor_app_resume_gap_cannot_be_classified_as_ha_stable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    class ResumedHA:
        origin = "https://ha.example.test"

        def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4,
            }

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            if commands[0]["type"].endswith("/start"):
                return [
                    {
                        "schema_version": 2,
                        "capture_id": "resumed-capture",
                        "ttl_seconds": 120,
                    }
                ]
            return [
                {
                    "schema_version": 2,
                    "observed_route": "active_proxy",
                    "complete": True,
                    "events": [
                        {
                            "event": "notification_decoded",
                            "session_generation": 4,
                            "decoded_packet_types": ["StatusData"],
                        }
                    ],
                }
            ]

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "vendor-resumed"
    output_dir.mkdir(mode=0o700)
    fingerprint = cli._device_fingerprint(
        "resume-run", device, "https://ha.example.test", "auto"
    )
    resume_state = {
        "run_id": "resume-run",
        "scenario_id": "recovery_reconnect",
        "device_fingerprint": fingerprint,
        "steps": [
            {"step_id": "baseline", "outcome": "pass", "session_generation": 4},
            {
                "step_id": "operator_action",
                "outcome": "pass",
                "action": "vendor-app contention",
                "operator_confirmed": True,
                "operator_app_result": "connected",
            },
        ],
    }
    clock = [100.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)

    result = cli._execute_recovery_suite(
        cast(Any, ResumedHA()),
        cast(Any, SimpleNamespace(non_interactive=False, route="auto")),
        device,
        output_dir,
        "resume-run",
        resume_state,
    )
    stored = json.loads((output_dir / "scenarios.json").read_text())
    observation = stored["steps"][-1]
    assert result == 2
    assert observation["ha_observation"] == "inconclusive"
    assert observation["outcome"] == "inconclusive"
