"""Guided reconnect observation and recovery contracts."""

from __future__ import annotations
import json
from typing import Any, cast
import pytest
from scripts.hil import api, cli, discovery


def _execute_recovery_suite(*args: Any) -> Any:
    return cast(Any, cli._execute_recovery_suite)(*args)


def test_recovery_suite_only_observes_operator_action_and_new_route(
    monkeypatch: Any, tmp_path: Any, capsys: Any
) -> None:
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    class RecoveryHA:
        origin = "https://ha.example.test"

        def __init__(self: Any) -> None:
            self.capabilities = iter(((True, 4), (False, 4), (True, 5)))
            self.commands: list[Any] = []
            self.capture: Any = None

        def hil_capabilities(self: Any, entry_id: Any) -> Any:
            connected, generation = next(self.capabilities)
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": connected,
                "status_fresh": connected,
                "session_generation": generation,
                "observed_route": "local_adapter",
            }

        def request_read_only_refresh(self: Any, button: Any) -> Any:
            from custom_components.allpowers_ble.protocol.codec import (
                encode_status_request,
            )

            assert button.entity_id == "button.station_refresh"
            self.commands.append(
                {
                    "type": "call_service",
                    "domain": "button",
                    "service": "press",
                    "target": {"entity_id": button.entity_id},
                }
            )
            self.capture.record(
                "write_attempt",
                frame=encode_status_request(),
                direction="tx",
                session_generation=5,
                transaction_id="status-refresh",
            )
            self.capture.record(
                "write_ok", session_generation=5, transaction_id="status-refresh"
            )
            self.capture.record(
                "notification_decoded",
                session_generation=5,
                decoded_packet_types=["StatusData"],
            )

        def websocket(self: Any, commands: Any) -> Any:
            self.commands.extend(commands)
            if commands[0]["type"].endswith("/start"):
                from custom_components.allpowers_ble.hil_trace import Capture
                from custom_components.allpowers_ble.route_attribution import (
                    ConnectedRoute,
                )

                self.capture = Capture(
                    "entry-safe", "operator", "run-safe", "recovery_reconnect", "auto"
                )
                self.capture.record("capture_started", session_generation=5)
                self.capture.observe_route(
                    5,
                    ConnectedRoute(
                        "local_adapter", "bluez", "bluez_device_path", adapter_id="hci0"
                    ),
                )
                return [
                    {
                        "schema_version": 2,
                        "capture_id": "capture-safe",
                        "ttl_seconds": 120,
                    }
                ]
            if commands[0]["type"].endswith("/fetch"):
                return [self.capture.snapshot()]
            self.capture.stop()
            return [self.capture.snapshot()]

    api_fake = RecoveryHA()
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
        refresh_button=api.ReadOnlyRefreshButton(
            entity_id="button.station_refresh",
            unique_id="private_station_refresh",
            platform="allpowers_ble",
            device_id="private-device",
            config_entry_id="entry-safe",
        ),
    )
    output_dir = tmp_path / "run"
    output_dir.mkdir(mode=0o700)
    answers = iter(("1", "1", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)

    result = _execute_recovery_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False,
                route="auto",
                guided_reconnect_required=True,
            ),
        ),
        device,
        output_dir,
        "run-safe",
    )

    assert result == 0
    prompt_output = capsys.readouterr().out
    assert "observed route: local_adapter" in prompt_output
    assert "Physical USB removal is not required" in prompt_output
    assert "wait for HA to detect the disconnect" in prompt_output
    assert "disrupts every device using that controller" in prompt_output
    assert "does not test a device Bluetooth toggle or an HA reload" in prompt_output
    assert api_fake.commands[0]["type"] == "allpowers_ble/hil/start"
    assert api_fake.commands[1] == {
        "type": "call_service",
        "domain": "button",
        "service": "press",
        "target": {"entity_id": "button.station_refresh"},
    }
    assert [command["type"] for command in api_fake.commands[2:]] == [
        "allpowers_ble/hil/fetch",
        "allpowers_ble/hil/stop",
    ]
    assert api_fake.commands[1]["domain"] == "button"
    stored = json.loads((output_dir / "scenarios.json").read_text())
    assert stored["steps"][-1]["outcome"] == "pass"
    assert stored["steps"][-1]["disconnect_observed"] is True
    assert stored["steps"][-1]["session_generation_before"] == 4
    assert stored["steps"][-1]["session_generation_after"] == 5
    assert stored["steps"][-1]["physical_outcome"] == "yes"


def test_guided_reconnect_waits_for_delayed_status_with_real_v2_trace_validation(
    monkeypatch: Any, tmp_path: Any
) -> None:
    from types import SimpleNamespace

    from custom_components.allpowers_ble.hil_trace import Capture
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute

    class DelayedReconnectHA:
        origin = "https://ha.example.test"

        def __init__(self: Any, clock: Any) -> None:
            self.clock = clock
            self.capture: Any = None
            self.capture_started_at = None
            self.status_recorded = False
            self.capability_calls = 0
            self.refresh_requested = False

        def hil_capabilities(self: Any, entry_id: Any) -> Any:
            self.capability_calls += 1
            connected = self.capability_calls != 2
            generation = 4 if self.capability_calls <= 2 else 5
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": connected,
                "status_fresh": connected,
                "session_generation": generation,
                "observed_route": "active_proxy",
            }

        def request_read_only_refresh(self: Any, button: Any) -> Any:
            from custom_components.allpowers_ble.protocol.codec import (
                encode_status_request,
            )

            assert button.entity_id == "button.station_refresh"
            assert self.capture is not None
            transaction_id = "synthetic-recovery-refresh"
            self.capture.record(
                "write_attempt",
                frame=encode_status_request(),
                direction="tx",
                session_generation=5,
                transaction_id=transaction_id,
            )
            self.capture.record(
                "write_ok", session_generation=5, transaction_id=transaction_id
            )
            self.refresh_requested = True

        def websocket(self: Any, commands: Any) -> Any:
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
                self.capture.record("capture_started", session_generation=5)
                self.capture.observe_route(
                    5,
                    ConnectedRoute(
                        "active_proxy",
                        "esphome",
                        "esphome_scanner_binding",
                        proxy_id="private-proxy-id",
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
                if (
                    not self.status_recorded
                    and self.refresh_requested
                    and self.clock[0] - self.capture_started_at >= 8
                ):
                    self.capture.record(
                        "notification_decoded",
                        session_generation=5,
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

            self.capture.stop()
            return [self.capture.snapshot()]

    clock = [100.0]
    api_fake = DelayedReconnectHA(clock)
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
        refresh_button=api.ReadOnlyRefreshButton(
            entity_id="button.station_refresh",
            unique_id="private_station_refresh",
            platform="allpowers_ble",
            device_id="private-device",
            config_entry_id="entry-safe",
        ),
    )
    output_dir = tmp_path / "guided-delayed-status"
    output_dir.mkdir(mode=0o700)
    answers = iter(("1", "1", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )

    result = _execute_recovery_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False,
                route="auto",
                guided_reconnect_required=True,
            ),
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )

    stored = json.loads((output_dir / "scenarios.json").read_text())
    observation = stored["steps"][-1]
    assert result == 0
    assert api_fake.capability_calls >= 2
    assert api_fake.status_recorded is True
    assert api_fake.refresh_requested is True
    assert cast(Any, api_fake).capture_started_at is not None
    assert clock[0] - cast(float, api_fake.capture_started_at) >= 8
    assert observation["disconnect_observed"] is True
    assert observation["session_generation_before"] == 4
    assert observation["session_generation_after"] == 5
    assert observation["fresh_status_telemetry"] is True
    assert observation["route_verified"] is True
    assert observation["trace_complete"] is True
    assert observation["physical_outcome"] == "yes"
    assert observation["outcome"] == "pass"


def test_guided_reconnect_is_inconclusive_without_explicit_disconnect(
    monkeypatch: Any, tmp_path: Any, capsys: Any
) -> None:
    from types import SimpleNamespace

    class NoObservedOutageHA:
        origin = "https://ha.example.test"

        def __init__(self: Any) -> None:
            self.calls = 0
            self.trace_commands: list[Any] = []

        def hil_capabilities(self: Any, entry_id: Any) -> Any:
            self.calls += 1
            if self.calls == 2:
                raise cli.HAAPIError("temporary unavailable")
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4 if self.calls == 1 else 5,
                "observed_route": "active_proxy",
            }

        def websocket(self: Any, commands: Any) -> Any:
            self.trace_commands.extend(commands)
            raise AssertionError("must not start recovery trace without disconnect")

    api_fake = NoObservedOutageHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "no-observed-outage"
    output_dir.mkdir(mode=0o700)
    clock = [100.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    answers = iter(("1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    result = _execute_recovery_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False,
                route="auto",
                guided_reconnect_required=True,
            ),
        ),
        device,
        output_dir,
        "run-no-observed-outage",
    )

    stored = json.loads((output_dir / "scenarios.json").read_text())
    action = stored["steps"][-1]
    assert result == 2
    assert action["step_id"] == "operator_action"
    assert action["outcome"] == "inconclusive"
    assert action["disconnect_observed"] is False
    assert "explicit disconnected state" in action["reason"]
    assert (
        "Inconclusive: no explicit HA disconnected snapshot" in capsys.readouterr().out
    )
    assert api_fake.trace_commands == []


def test_guided_reconnect_does_not_pass_without_restoration_confirmation(
    monkeypatch: Any, tmp_path: Any
) -> None:
    from types import SimpleNamespace

    class InterruptedRouteHA:
        origin = "https://ha.example.test"

        def __init__(self: Any) -> None:
            self.calls = 0
            self.trace_started = False

        def hil_capabilities(self: Any, entry_id: Any) -> Any:
            self.calls += 1
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": self.calls != 2,
                "status_fresh": self.calls != 2,
                "session_generation": 4,
                "observed_route": "active_proxy",
            }

        def websocket(self: Any, commands: Any) -> Any:
            self.trace_started = True
            raise AssertionError("must not capture before restoration is confirmed")

    api_fake = InterruptedRouteHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "restoration-unconfirmed"
    output_dir.mkdir(mode=0o700)
    answers = iter(("1", "1", "0"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "sleep", lambda _: None)

    result = _execute_recovery_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False,
                route="auto",
                guided_reconnect_required=True,
            ),
        ),
        device,
        output_dir,
        "run-restoration-unconfirmed",
    )

    action = json.loads((output_dir / "scenarios.json").read_text())["steps"][-1]
    assert result == 2
    assert action["step_id"] == "operator_action"
    assert action["outcome"] == "inconclusive"
    assert action["disconnect_observed"] is True
    assert "restoration" in action["reason"]
    assert api_fake.trace_started is False


def test_guided_reconnect_cancellation_after_disconnect_keeps_inconclusive_checkpoint(
    monkeypatch: Any, tmp_path: Any
) -> None:
    from types import SimpleNamespace

    class InterruptedRouteHA:
        origin = "https://ha.example.test"
        calls = 0

        def hil_capabilities(self: Any, entry_id: Any) -> Any:
            self.calls += 1
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": self.calls != 2,
                "status_fresh": self.calls != 2,
                "session_generation": 4,
                "observed_route": "active_proxy",
            }

    api_fake = InterruptedRouteHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "cancel-after-disconnect"
    output_dir.mkdir(mode=0o700)
    answers = iter(("1", "1"))

    def cancel_at_restore(_prompt: Any) -> Any:
        try:
            return next(answers)
        except StopIteration as ex:
            raise KeyboardInterrupt from ex

    monkeypatch.setattr("builtins.input", cancel_at_restore)
    monkeypatch.setattr(cli, "sleep", lambda _: None)

    with pytest.raises(cli.HAAPIError, match="Recovery run interrupted"):
        _execute_recovery_suite(
            api_fake,
            SimpleNamespace(
                non_interactive=False,
                route="auto",
                guided_reconnect_required=True,
            ),
            device,
            output_dir,
            "run-cancel-after-disconnect",
        )

    steps = json.loads((output_dir / "scenarios.json").read_text())["steps"]
    action = next(step for step in steps if step["step_id"] == "operator_action")
    assert action["outcome"] == "inconclusive"
    assert action["disconnect_observed"] is True
    assert action["operator_confirmed"] is False
    assert steps[-1] == {"step_id": "interrupted", "outcome": "inconclusive"}


def test_recovery_transient_api_failure_does_not_prove_new_ble_session(
    monkeypatch: Any, tmp_path: Any
) -> None:
    from types import SimpleNamespace

    class TransientFailureHA:
        origin = "https://ha.example.test"

        def __init__(self: Any) -> None:
            self.calls = 0
            self.trace_starts = 0

        def hil_capabilities(self: Any, entry_id: Any) -> Any:
            self.calls += 1
            if self.calls == 2:
                raise cli.HAAPIError("transient websocket failure")
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4,
            }

        def websocket(self: Any, commands: Any) -> Any:
            if commands[0]["type"].endswith("/start"):
                self.trace_starts += 1
                return [{"schema_version": 2, "capture_id": "unexpected"}]
            raise AssertionError("same-generation API recovery must not capture")

    api_fake = TransientFailureHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "transient-recovery"
    output_dir.mkdir(mode=0o700)
    clock = [100.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])

    def advance(seconds: Any) -> Any:
        clock[0] += seconds

    monkeypatch.setattr(cli, "sleep", advance)
    answers = iter(("1", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    result = _execute_recovery_suite(
        cast(Any, api_fake),
        SimpleNamespace(non_interactive=False, route="auto"),
        device,
        output_dir,
        "run-transient",
    )

    stored = json.loads((output_dir / "scenarios.json").read_text())
    assert result == 2
    assert api_fake.trace_starts == 0
    assert stored["steps"][-1]["outcome"] == "inconclusive"
    assert stored["steps"][-1]["disconnect_observed"] is False


def test_recovery_resume_observes_only_and_does_not_repeat_operator_action(
    monkeypatch: Any, tmp_path: Any
) -> None:
    from types import SimpleNamespace

    class RecoveryHA:
        origin = "https://ha.example.test"

        def __init__(self: Any) -> None:
            self.commands: list[Any] = []

        def hil_capabilities(self: Any, entry_id: Any) -> Any:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 5,
            }

        def websocket(self: Any, commands: Any) -> Any:
            self.commands.extend(commands)
            if commands[0]["type"].endswith("/start"):
                return [{"schema_version": 2, "capture_id": "capture-resumed"}]
            return [
                {
                    "schema_version": 2,
                    "observed_route": "active_proxy",
                    "complete": True,
                }
            ]

    api_fake = RecoveryHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "resume"
    output_dir.mkdir(mode=0o700)
    prompts: list[str] = []

    def record_prompt(prompt: str) -> str:
        prompts.append(prompt)
        return "1"

    monkeypatch.setattr("builtins.input", record_prompt)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)
    fingerprint = cli._device_fingerprint("0123456789abcdef", device, api_fake.origin)
    resume_state = {
        "run_id": "0123456789abcdef",
        "scenario_id": "recovery_reconnect",
        "device_fingerprint": fingerprint,
        "steps": [
            {
                "step_id": "baseline",
                "outcome": "pass",
                "session_generation": 4,
                "observed_route": "active_proxy",
            },
            {
                "step_id": "operator_action",
                "outcome": "pass",
                "action": "route interruption and restoration",
                "operator_confirmed": True,
                "disconnect_observed": True,
                "observed_connected": False,
                "restoration_confirmed": True,
            },
        ],
    }

    result = _execute_recovery_suite(
        cast(Any, api_fake),
        SimpleNamespace(non_interactive=False, route="auto"),
        device,
        output_dir,
        "0123456789abcdef",
        resume_state,
    )

    assert result == 0
    assert len(prompts) == 1
    assert [command["type"] for command in api_fake.commands] == [
        "allpowers_ble/hil/start",
        "allpowers_ble/hil/stop",
    ]
