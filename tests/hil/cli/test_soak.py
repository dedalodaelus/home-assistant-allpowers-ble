"""Soak duration, keepalive, and evidence scope contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.hil import cli, discovery


def test_soak_requires_a_verified_normalized_telemetry_value() -> None:
    assert cli._has_verified_telemetry(
        {"battery": {"value": 89, "source": "ha_rest_entity_state", "verified": True}}
    )
    assert not cli._has_verified_telemetry(
        {"battery": {"value": None, "source": "unavailable", "verified": False}}
    )
    assert not cli._has_verified_telemetry({"battery": 89})
    non_measurements = {
        key: {"value": value, "source": "ha_rest_entity_state", "verified": True}
        for key, value in {
            "connected": "on",
            "telemetry_available": "on",
            "hardware_version": "0.3",
            "firmware_version": "0.2",
        }.items()
    }
    assert not cli._has_verified_telemetry(non_measurements)
    assert not cli._has_verified_telemetry(
        {"battery": {"value": True, "source": "ha_rest_entity_state", "verified": True}}
    )


def test_soak_without_numeric_measurements_cannot_start_a_passing_segment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )

    class SoakHA:
        origin = "https://ha.example.test"

        def hil_capabilities(self, _entry: str) -> dict[str, Any]:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 1,
                "model": "R600",
                "profile": "r600-hw-0.3",
                "settings_options": {
                    "keepalive_enabled": True,
                    "keepalive_interval_seconds": 540,
                    "stale_timeout_seconds": 600,
                },
                "capabilities": {"write_settings_keepalive": True},
            }

    def interrupt_sleep(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "monotonic", lambda: 100.0)
    monkeypatch.setattr(cli, "sleep", interrupt_sleep)
    monkeypatch.setattr(
        cli,
        "read_only_sample",
        lambda *_: {
            key: {"value": value, "source": "ha_rest_entity_state", "verified": True}
            for key, value in {
                "connected": "on",
                "telemetry_available": "on",
                "hardware_version": "0.3",
                "firmware_version": "0.2",
            }.items()
        },
    )
    output_dir = tmp_path / "soak-non-measurements"
    output_dir.mkdir(mode=0o700)

    result = cli._execute_soak_suite(
        cast(Any, SoakHA()),
        cast(Any, SimpleNamespace(route="auto")),
        device,
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    sample_lines = (output_dir / "soak_samples_001.jsonl").read_text().splitlines()
    assert result == 2
    assert checkpoint["steps"] == []
    assert json.loads(sample_lines[-1])["event"] == "sample_gap"


class _SoakObserverStarted(Exception):
    """Stop gate tests at the first point where soak observation would begin."""


def _soak_gate_services(prompt: Any) -> Any:
    from types import SimpleNamespace

    def start_observer() -> None:
        raise _SoakObserverStarted

    scenario = SimpleNamespace(
        id="soak_24h_observation",
        parameters={"duration_seconds": 86_400, "trace_interval_seconds": 3_600},
    )
    return SimpleNamespace(
        load_scenarios=lambda: [scenario],
        device_fingerprint=lambda *_: "private-test-fingerprint",
        write_scenario_progress=lambda *_: None,
        monotonic=start_observer,
        prompt=prompt,
    )


def _soak_gate_snapshot(
    *, enabled: bool, supported: bool = True, include_settings: bool = True
) -> dict[str, Any]:
    snapshot = {
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "session_generation": 1,
        "capabilities": {"write_settings_keepalive": supported},
    }
    if include_settings:
        snapshot["settings_options"] = {
            "keepalive_enabled": enabled,
            "keepalive_interval_seconds": 540,
            "stale_timeout_seconds": 600,
        }
    return snapshot


def _run_soak_gate(
    api_fake: Any,
    services: Any,
    tmp_path: Path,
    *,
    non_interactive: bool,
    allow: bool = False,
) -> int:
    from types import SimpleNamespace

    from scripts.hil.soak import _execute_soak_suite

    device = SimpleNamespace(config_entry_id="entry-safe", entry_state="loaded")
    return _execute_soak_suite(
        api_fake,
        cast(
            Any,
            SimpleNamespace(
                route="auto",
                non_interactive=non_interactive,
                allow_keepalive_disabled=allow,
            ),
        ),
        cast(Any, device),
        tmp_path,
        "0123456789abcdef",
        services,
    )


def test_soak_keepalive_gate_blocks_noninteractive_without_override(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class FakeHA:
        origin = "https://ha.example.test"
        websocket_calls: list[dict[str, Any]] = []

        def hil_capabilities(self, _entry: str) -> dict[str, Any]:
            return _soak_gate_snapshot(enabled=False)

        def websocket(self, commands: list[dict[str, Any]]) -> list[Any]:
            self.websocket_calls.extend(commands)
            return []

    api_fake = FakeHA()
    samples: list[str] = []
    services = _soak_gate_services(prompt=lambda _question, **_kwargs: "")

    def read_sample(*_args: Any) -> dict[str, Any]:
        samples.append("sample")
        return {}

    services.read_only_sample = read_sample

    result = _run_soak_gate(api_fake, services, tmp_path, non_interactive=True)

    assert result == 2
    assert "Enable settings keepalive" in capsys.readouterr().out
    assert samples == []
    assert api_fake.websocket_calls == []


def _record_prompt(prompts: list[str], question: str) -> str:
    prompts.append(question)
    return ""


def test_soak_keepalive_gate_rereads_after_interactive_enable(
    tmp_path: Path,
) -> None:
    class FakeHA:
        origin = "https://ha.example.test"
        websocket_calls = []

        def __init__(self) -> None:
            self.snapshots: list[dict[str, Any]] = [
                _soak_gate_snapshot(enabled=False),
                _soak_gate_snapshot(enabled=True),
            ]
            self.capability_reads = 0

        def hil_capabilities(self, _entry: str) -> dict[str, Any]:
            self.capability_reads += 1
            return self.snapshots.pop(0)

        def websocket(self, commands: list[dict[str, Any]]) -> list[Any]:
            self.websocket_calls.extend(commands)
            return []

    api_fake = FakeHA()
    prompts: list[str] = []
    services = _soak_gate_services(
        prompt=lambda question, **_kwargs: _record_prompt(prompts, question)
    )

    with pytest.raises(_SoakObserverStarted):
        _run_soak_gate(api_fake, services, tmp_path, non_interactive=False)

    assert api_fake.capability_reads == 2
    assert len(prompts) == 1
    assert api_fake.websocket_calls == []


def test_soak_keepalive_override_starts_with_warning_and_no_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class FakeHA:
        origin = "https://ha.example.test"
        websocket_calls = []

        def hil_capabilities(self, _entry: str) -> dict[str, Any]:
            return _soak_gate_snapshot(enabled=False)

        def websocket(self, commands: list[dict[str, Any]]) -> list[Any]:
            self.websocket_calls.extend(commands)
            return []

    api_fake = FakeHA()
    services = _soak_gate_services(prompt=lambda _question, **_kwargs: "")

    with pytest.raises(_SoakObserverStarted):
        _run_soak_gate(
            api_fake,
            services,
            tmp_path,
            non_interactive=True,
            allow=True,
        )

    assert "explicit override" in capsys.readouterr().out
    assert api_fake.websocket_calls == []


@pytest.mark.parametrize(
    ("include_settings", "supported"),
    [(False, True), (True, False)],
)
def test_soak_keepalive_override_still_requires_verified_supported_option(
    tmp_path: Path, include_settings: bool, supported: bool
) -> None:
    class FakeHA:
        origin = "https://ha.example.test"
        websocket_calls = []

        def hil_capabilities(self, _entry: str) -> dict[str, Any]:
            return _soak_gate_snapshot(
                enabled=False,
                supported=supported,
                include_settings=include_settings,
            )

        def websocket(self, commands: list[dict[str, Any]]) -> list[Any]:
            self.websocket_calls.extend(commands)
            return []

    api_fake = FakeHA()
    services = _soak_gate_services(prompt=lambda _question, **_kwargs: "")

    result = _run_soak_gate(
        api_fake,
        services,
        tmp_path,
        non_interactive=True,
        allow=True,
    )

    assert result == 2
    assert api_fake.websocket_calls == []


def _soak_fake_runtime(suite: str, mode: str) -> tuple[Any, Any, Any]:
    from datetime import UTC, datetime, timedelta

    class FakeClock:
        value = 10_000.0
        overlong_gap_injected = False

        def monotonic(self) -> float:
            return self.value

        def sleep(self, seconds: float) -> None:
            self.value += seconds
            if (
                mode in {"overlong_gap", "recovering_gap"}
                and not self.overlong_gap_injected
            ):
                self.value += 700 if mode == "overlong_gap" else 120
                self.overlong_gap_injected = True
            if mode == "interrupted" and self.value - 10_000 >= 600:
                raise KeyboardInterrupt

    class FakeDateTime:
        @staticmethod
        def now(tz: Any = UTC) -> datetime:
            base = datetime(2026, 1, 1, tzinfo=tz)
            elapsed = clock.value - 10_000.0
            if mode == "clock_jump" and elapsed >= 600:
                elapsed += 1200
            return base + timedelta(seconds=elapsed)

    clock = FakeClock()

    class SoakHA:
        origin = "https://ha.example.test"

        def __init__(self) -> None:
            self.capture = 0
            self.commands: list[str] = []

        def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
            elapsed = clock.value - 10_000
            connected = not (
                (mode == "cutoff" and elapsed >= 600)
                or (
                    mode == "repeated_cutoff"
                    and (600 <= elapsed < 900 or 1500 <= elapsed < 2400)
                )
            )
            status_fresh = connected and not (
                mode == "cached_notifications" and elapsed >= 600
            )
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": connected,
                "status_fresh": status_fresh,
                "settings_fresh": True,
                "session_generation": 2
                if mode == "session_change" and elapsed >= 900
                else 1,
                "status_notification_count": (
                    None
                    if mode == "marker_loss" and elapsed >= 600
                    else 12
                    if mode == "cached_notifications"
                    else int(
                        (
                            elapsed - 900
                            if mode == "session_change" and elapsed >= 900
                            else elapsed
                        )
                        // 60
                    )
                ),
                "model": "R600",
                "profile": "r600-hw-0.3",
                "settings_options": {
                    "keepalive_enabled": True,
                    "keepalive_interval_seconds": 540,
                    "stale_timeout_seconds": 600,
                },
                "capabilities": {"write_settings_keepalive": True},
            }

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            command = commands[0]
            self.commands.append(command["type"])
            if command["type"].endswith("/start"):
                self.capture += 1
                return [
                    {
                        "schema_version": 2,
                        "capture_id": f"capture-{self.capture}",
                        "ttl_seconds": 30,
                    }
                ]
            if mode == "trace_incomplete":
                route = "unverified"
                events = []
                route_observations = []
                dropped_events = 1
                complete = False
            else:
                route = (
                    "active_proxy"
                    if mode == "mixed_routes" and self.capture % 2 == 0
                    else "local_adapter"
                )
                utc = datetime(2026, 1, 1, tzinfo=UTC).isoformat()
                proof = (
                    {
                        "backend_kind": "bluez",
                        "evidence": "bluez_device_path",
                        "adapter_id": "hci0",
                    }
                    if route == "local_adapter"
                    else {
                        "backend_kind": "esphome",
                        "evidence": "esphome_scanner_binding",
                        "proxy_id": "proxy-test",
                    }
                )
                observation = {
                    "session_generation": 2
                    if mode == "session_change" and clock.value - 10_000 >= 900
                    else 1,
                    "seq": 1,
                    "utc": utc,
                    "elapsed_ms": 1,
                    "observed_route": route,
                    **proof,
                }
                events = [
                    {
                        "schema_version": 2,
                        "seq": 1,
                        "utc": utc,
                        "elapsed_ms": 1,
                        "run_id": "0123456789abcdef",
                        "scenario_id": (
                            "short_stability_observation"
                            if suite == "stability-short"
                            else "soak_24h_observation"
                        ),
                        "event": "route_observed",
                        "session_generation": 2
                        if mode == "session_change" and clock.value - 10_000 >= 900
                        else 1,
                        "layer": "gatt_api",
                        "observed_route": route,
                        **proof,
                    }
                ]
                route_observations = [observation]
                dropped_events = 0
                complete = True
            return [
                {
                    "schema_version": 2,
                    "capture_scope": "runtime_entry",
                    "capture_id": command["capture_id"],
                    "run_id": "0123456789abcdef",
                    "scenario_id": (
                        "short_stability_observation"
                        if suite == "stability-short"
                        else "soak_24h_observation"
                    ),
                    "requested_route": "auto",
                    "qualification_allowed": False,
                    "observed_route": route,
                    "capture_layer": "gatt_api_not_rf",
                    "private_raw_bytes": True,
                    "closed": True,
                    "expired": False,
                    "complete": complete,
                    "termination_reason": "requested_stop",
                    "event_count": len(events),
                    "frame_count": 0,
                    "dropped_events": dropped_events,
                    "dropped_frames": 0,
                    "has_gatt_frames": False,
                    "events": events,
                    "frames": [],
                    "route_observations": route_observations,
                }
            ]

    return clock, FakeDateTime, SoakHA()


@pytest.mark.parametrize(
    ("suite", "mode", "expected_outcome"),
    [
        ("soak-24h", "steady", "pass"),
        ("stability-short", "steady", "pass"),
        ("stability-short", "mixed_routes", "inconclusive"),
        ("stability-short", "trace_incomplete", "inconclusive"),
        ("stability-short", "missing_telemetry", "inconclusive"),
        ("stability-short", "cached_notifications", "inconclusive"),
        ("stability-short", "marker_loss", "pass"),
        ("stability-short", "cutoff", "inconclusive"),
        ("stability-short", "session_change", "inconclusive"),
        ("stability-short", "repeated_cutoff", "inconclusive"),
        ("stability-short", "interrupted", "inconclusive"),
        ("stability-short", "overlong_gap", "inconclusive"),
        ("stability-short", "clock_jump", "inconclusive"),
        ("stability-short", "storage_cap", "inconclusive"),
        ("stability-short", "recovering_gap", "pass"),
        ("stability-short", "resumed", "pass"),
    ],
)
def test_soak_fake_clock_preserves_scope_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    suite: str,
    mode: str,
    expected_outcome: str,
) -> None:
    import os
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    clock, FakeDateTime, api_fake = _soak_fake_runtime(suite, mode)
    duration = 1800 if suite == "stability-short" else 86400
    minimum_samples = 31 if suite == "stability-short" else 289
    minimum_traces = 6 if suite == "stability-short" else 24
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "soak"
    output_dir.mkdir(mode=0o700)
    monkeypatch.setattr(cli, "monotonic", clock.monotonic)
    monkeypatch.setattr(cli, "sleep", clock.sleep)
    monkeypatch.setattr(cli, "datetime", FakeDateTime)
    monkeypatch.setattr(
        cli,
        "read_only_sample",
        lambda *_: (
            {}
            if mode == "missing_telemetry"
            else {
                "battery": {
                    "value": 89,
                    "source": "ha_rest_entity_state",
                    "verified": True,
                }
            }
        ),
    )

    def save_trace(trace_dir: Path, trace: dict[str, Any]) -> None:
        fd = os.open(
            trace_dir / "trace.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
        )
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"observed_route": trace["observed_route"]}, stream)

    monkeypatch.setattr(cli, "_save_private_trace", save_trace)

    resume_state = None
    if mode == "resumed":
        resume_state = {
            "steps": [
                {
                    "step_id": "soak_segment",
                    "segment": 1,
                    "outcome": "inconclusive",
                    "trace_count": 1,
                    "sample_file_index": 1,
                    "measured_seconds": 600.0,
                }
            ]
        }
    if mode == "storage_cap":
        load_scenarios = cli.load_scenarios

        def load_capped_scenarios() -> tuple[Any, ...]:
            scenarios = load_scenarios()
            for scenario in scenarios:
                if scenario.id == "short_stability_observation":
                    scenario.parameters["max_bytes"] = 4096
            return scenarios

        monkeypatch.setattr(cli, "load_scenarios", load_capped_scenarios)

    result = cli._execute_soak_suite(
        cast(Any, api_fake),
        cast(Any, SimpleNamespace(route="auto", suite=suite)),
        device,
        output_dir,
        "0123456789abcdef",
        resume_state,
    )

    assert result == (0 if expected_outcome == "pass" else 2)
    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    if suite == "stability-short":
        assert checkpoint["scenario_id"] == "short_stability_observation"
    else:
        assert checkpoint["scenario_id"] == "soak_24h_observation"
    assert checkpoint["steps"][-1]["outcome"] == expected_outcome
    if mode in {"steady", "mixed_routes"}:
        segment = checkpoint["steps"][-1]
        assert segment["measured_seconds"] >= duration
        assert segment["sample_count"] >= minimum_samples
        assert segment["trace_count"] >= minimum_traces
    if mode == "mixed_routes":
        assert checkpoint["steps"][-1]["route"] == "mixed"
    if suite == "stability-short" and mode == "steady":
        segment = checkpoint["steps"][-1]
        assert segment["status_notifications_observed"] == 30
        sample_rows: list[dict[str, Any]] = []
        for sample_path in sorted(output_dir.glob("stability_samples_*.jsonl")):
            sample_rows.extend(
                json.loads(line)
                for line in sample_path.read_text(encoding="utf-8").splitlines()
                if json.loads(line).get("event") == "sample"
            )
        deltas = [
            row["status_notifications_since_previous_poll"] for row in sample_rows
        ]
        assert sum(deltas) == segment["status_notifications_observed"]
        assert any(delta > 0 for delta in deltas)
    if mode == "cutoff":
        assert all(step["outcome"] != "fail" for step in checkpoint["steps"])
        assert any(
            step.get("disconnect_observed") is True for step in checkpoint["steps"]
        )
        cutoff_segment = next(
            step for step in checkpoint["steps"] if step.get("disconnect_observed")
        )
        assert cutoff_segment["sample_count"] > 0
        assert cutoff_segment["trace_count"] > 0
        assert "station_cutoff_observed" not in cutoff_segment
    if mode == "session_change":
        segments = [
            step for step in checkpoint["steps"] if step["step_id"] == "soak_segment"
        ]
        assert len(segments) == 2
        assert segments[0]["reason"] == "GATT session generation changed"
        assert segments[0]["sample_count"] < minimum_samples
        assert segments[0]["measured_seconds"] < duration
        assert segments[0]["trace_count"] < minimum_traces
        assert segments[1]["sample_count"] < minimum_samples
        assert segments[1]["measured_seconds"] < duration
        assert segments[1]["trace_count"] < minimum_traces
        assert segments[1]["last_session_generation"] == 2
        assert segments[0]["status_notifications_observed"] == 14
        sample_rows = []
        for sample_path in sorted(output_dir.glob("stability_samples_*.jsonl")):
            sample_rows.extend(
                json.loads(line)
                for line in sample_path.read_text(encoding="utf-8").splitlines()
                if json.loads(line).get("event") == "sample"
            )
        first_generation_deltas = [
            row["status_notifications_since_previous_poll"]
            for row in sample_rows
            if row["session_generation"] == 1
        ]
        second_generation_deltas = [
            row["status_notifications_since_previous_poll"]
            for row in sample_rows
            if row["session_generation"] == 2
        ]
        assert sum(first_generation_deltas) == 14
        assert second_generation_deltas[0] is None
        assert (
            sum(delta for delta in second_generation_deltas if delta is not None)
            == (segments[1]["status_notifications_observed"])
        )
        assert segments[1]["status_notifications_observed"] > 0
        assert all(delta in {0, 1} for delta in first_generation_deltas)
        assert all(delta in {None, 0, 1} for delta in second_generation_deltas)
    if mode == "cached_notifications":
        segment = next(
            step for step in checkpoint["steps"] if step.get("sample_count", 0) > 0
        )
        assert segment["fresh_status_sample_count"] > 0
        assert segment["status_notification_marker_available"] is True
        assert segment["status_notifications_observed"] == 0
        sample_rows = []
        for sample_path in sorted(output_dir.glob("stability_samples_*.jsonl")):
            sample_rows.extend(
                json.loads(line)
                for line in sample_path.read_text(encoding="utf-8").splitlines()
                if json.loads(line).get("event") == "sample"
            )
        assert len(sample_rows) > 1
        assert all(row["status_fresh"] is True for row in sample_rows)
        assert all(row["status_notification_count"] == 12 for row in sample_rows)
        assert all(
            row["status_notifications_since_previous_poll"] == 0 for row in sample_rows
        )
        from scripts.hil.evidence import _public_observation

        public = _public_observation(checkpoint["scenario_id"], segment)
        assert public["observation"]["status_notification_marker_available"] is True
        assert public["observation"]["status_notifications_observed"] == 0
    if mode == "marker_loss":
        segment = checkpoint["steps"][-1]
        sample_rows = []
        for sample_path in sorted(output_dir.glob("stability_samples_*.jsonl")):
            sample_rows.extend(
                json.loads(line)
                for line in sample_path.read_text(encoding="utf-8").splitlines()
                if json.loads(line).get("event") == "sample"
            )
        lost_marker_rows = [
            row for row in sample_rows if row["status_notification_count"] is None
        ]
        assert lost_marker_rows
        assert all(
            row["status_notifications_since_previous_poll"] is None
            for row in lost_marker_rows
        )
        assert segment["status_notification_marker_available"] is False
        assert segment["status_notifications_observed"] is None
        from scripts.hil.evidence import _public_observation

        public = _public_observation(checkpoint["scenario_id"], segment)
        assert public["observation"]["status_notification_marker_available"] is False
        assert "status_notifications_observed" not in public["observation"]
    if mode in {"cutoff", "repeated_cutoff", "missing_telemetry"}:
        terminal = checkpoint["steps"][-1]
        assert terminal["measured_seconds"] == 0
        assert terminal["sample_count"] == 0
        assert terminal["fresh_status_sample_count"] == 0
        assert terminal["trace_count"] == 0
        from scripts.hil.evidence import _public_observation

        public = _public_observation(checkpoint["scenario_id"], terminal)
        assert public["actual"] == "inconclusive"
        assert public["observation"]["measured_seconds"] == 0
        assert public["observation"]["sample_count"] == 0
    if mode == "repeated_cutoff":
        assert len(checkpoint["steps"]) >= 3
    if mode == "overlong_gap":
        assert any(
            step.get("maximum_gap_seconds", 0) > 120 for step in checkpoint["steps"]
        )
    if mode == "recovering_gap":
        segments = [
            step for step in checkpoint["steps"] if step["step_id"] == "soak_segment"
        ]
        assert len(segments) == 2
        assert segments[0]["outcome"] == "inconclusive"
        assert segments[1]["outcome"] == "pass"
        assert segments[1]["measured_seconds"] >= duration
        assert segments[1]["trace_count"] >= minimum_traces
        assert segments[1]["maximum_gap_seconds"] <= 120
    if mode == "clock_jump":
        assert any(
            step.get("clock_discontinuities", 0) > 0 for step in checkpoint["steps"]
        )
    if mode == "storage_cap":
        assert checkpoint["steps"][-1]["data_limit_hit"] is True
    if mode == "resumed":
        assert len(checkpoint["steps"]) == 2
        assert checkpoint["steps"][0]["restart_discontinuity"] is True
        assert checkpoint["steps"][0]["outcome"] == "inconclusive"
        assert checkpoint["steps"][1]["segment"] == 2
        assert checkpoint["steps"][1]["outcome"] == "pass"
    assert len(api_fake.commands) % 2 == 0
    assert all(
        command in {"allpowers_ble/hil/start", "allpowers_ble/hil/stop"}
        for command in api_fake.commands
    )
    if mode in {"steady", "mixed_routes", "cutoff", "repeated_cutoff"}:
        sample_prefix = "stability" if suite == "stability-short" else "soak"
        assert (output_dir / f"{sample_prefix}_samples_001.jsonl").exists()
