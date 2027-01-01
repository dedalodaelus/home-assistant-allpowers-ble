"""Output scenario selection and restoration contracts."""

from __future__ import annotations

import json
import builtins
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.hil import cli, discovery


def test_car_charger_scenario_covers_settings_confirmation_window() -> None:
    from scripts.hil.scenarios import load_scenarios

    scenario = next(
        item for item in load_scenarios() if item.id == "output_car_charger_cycle"
    )

    assert [step["timeout_seconds"] for step in scenario.steps] == [61, 61]


def test_car_charger_restoration_observes_full_settings_window() -> None:
    from types import SimpleNamespace

    from scripts.hil.output_restoration import _observe_restoration_state

    clock = [0.0]
    polls: list[float] = []

    class SilentCarChargerHA:
        def hil_capabilities(self, _entry_id: str) -> dict[str, Any]:
            polls.append(clock[0])
            return {
                "session_generation": 9,
                "connected": True,
                "settings_fresh": True,
            }

        def control_state(self, _key: str, _entity_id: str) -> dict[str, Any]:
            return {"available": True, "state": "on"}

    services = SimpleNamespace(
        monotonic=lambda: clock[0],
        sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )
    cleanup: dict[str, Any] = {"session_generation": 9}
    _observe_restoration_state(
        cast(Any, SilentCarChargerHA()),
        cast(Any, services),
        "entry-safe",
        "car_charger",
        "switch.private_car_charger",
        "off",
        "settings_fresh",
        cleanup,
    )

    assert clock[0] == 61.0
    assert polls[-1] >= 60.0


@pytest.mark.parametrize(
    ("suite", "scenario_id", "requested_action"),
    [
        ("outputs", "output_dc_cycle", "switch"),
        ("outputs", "output_light_cycle", "switch"),
        ("outputs", "output_car_charger_cycle", "switch"),
        ("settings", "settings_eco_mode", "switch"),
        ("settings", "settings_work_mode", "select"),
        ("settings", "settings_eco_timeout", "select"),
    ],
)
def test_scenario_selection_is_a_side_effect_free_dry_run(
    suite: str,
    scenario_id: str,
    requested_action: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = cli.make_parser().parse_args(
        ["run", "--suite", suite, "--scenario-id", scenario_id, "--dry-run"]
    )

    assert cli.execute(args) == 0
    output = capsys.readouterr().out
    assert f"{scenario_id} [{suite}]" in output
    assert "ac_on [outputs]" not in output
    assert f"requested actions: {requested_action}" in output


@pytest.mark.parametrize(
    "failure_mode",
    [
        "safe",
        "pending",
        "ambiguous",
        "race_after_cleanup_trace",
        "pending_after_restore",
        "feature_denied_before_restore",
        "feature_denied_at_restore_write",
    ],
)
@pytest.mark.parametrize(
    ("scenario_id", "control_key"),
    [
        ("output_ac_cycle", "ac_output"),
        ("output_car_charger_cycle", "car_charger"),
        ("output_dc_cycle", "dc_output"),
        ("output_light_cycle", "light"),
    ],
)
def test_output_scenario_restoration_requires_fresh_safe_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure_mode: str,
    scenario_id: str,
    control_key: str,
) -> None:
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    class RestoreHA:
        origin = "https://ha.example.test"

        def __init__(self) -> None:
            self.state = "off"
            self.starts = 0
            self.capability_calls = 0
            self.actions: list[Any] = []
            self.pending = False
            self.off_attempts = 0

        def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
            self.capability_calls += 1
            result = {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": self.pending,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 7,
                "capabilities": {
                    "write_output_controls": True,
                    "write_settings_controls": True,
                    "car_charger_enabled": True,
                },
            }
            if failure_mode in {
                "feature_denied_before_restore",
                "feature_denied_at_restore_write",
            }:
                denied_call = (
                    5 if failure_mode == "feature_denied_before_restore" else 6
                )
                result.update(
                    {
                        "schema_version": 2,
                        "features": {
                            "light_output" if control_key == "light" else control_key: {
                                "production_authorized": self.capability_calls
                                < denied_call,
                                "physical_presence": "present",
                                "candidate_hil_eligible": False,
                                "runtime_ready": True,
                            }
                        },
                    }
                )
            return result

        def control_state(self, key: str, entity_id: str) -> dict[str, Any]:
            return {"available": True, "state": self.state}

        def call_control(self, key: str, entity_id: str, value: str) -> None:
            self.actions.append(value)
            if value == "off":
                self.off_attempts += 1
                if (
                    failure_mode
                    in {
                        "ambiguous",
                        "race_after_cleanup_trace",
                        "pending_after_restore",
                    }
                    and self.off_attempts == 1
                ):
                    raise cli.HAAPIError("service acknowledgement lost")
            self.state = value
            if value == "off" and failure_mode == "pending_after_restore":
                self.pending = True

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            command = commands[0]
            if command["type"].endswith("/start"):
                self.starts += 1
                if self.starts == 3 and failure_mode == "race_after_cleanup_trace":
                    self.state = "off"
                if self.starts == 2 and failure_mode not in {
                    "ambiguous",
                    "race_after_cleanup_trace",
                    "pending_after_restore",
                }:
                    self.pending = failure_mode == "pending"
                    raise cli.HAAPIError("trace unavailable")
                return [
                    {
                        "schema_version": 2,
                        "capture_id": f"capture-{self.starts}",
                    }
                ]
            return [
                {
                    "schema_version": 2,
                    "capture_id": command["capture_id"],
                    "events": [],
                    "frames": [],
                    "complete": True,
                    "observed_route": "local_adapter",
                }
            ]

    api_fake = RestoreHA()
    output_dir = tmp_path / "restore-run"
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={control_key: f"switch.private_{control_key}"},
        config_entry_id="entry-safe",
    )
    inputs = iter(
        ("1", "1", "1", "3", "1", "1")
        if failure_mode
        in {"ambiguous", "race_after_cleanup_trace", "pending_after_restore"}
        else ("1", "1", "1", "1")
    )
    clock = [10_000.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(inputs))
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        cli,
        "correlate_transaction",
        lambda trace, **kwargs: {"transaction_id": trace["capture_id"]},
    )

    def save_trace(trace_dir: Path, trace: dict[str, Any]) -> None:
        (trace_dir / "trace.json").write_text(json.dumps(trace))

    monkeypatch.setattr(cli, "_save_private_trace", save_trace)
    result = cli._execute_output_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False, route="auto", scenario_id=scenario_id
            ),
        ),
        device,
        {},
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    cleanup = checkpoint["steps"][-1]
    assert result == 2
    if failure_mode == "safe":
        assert cleanup.get("service_attempted") is not True
        assert cleanup["cleanup_attempted"] is True
        assert api_fake.actions == ["on", "off"]
        assert cleanup["cleanup_service_attempted"] is True
        assert cleanup["cleanup_outcome"] == "pass"
        assert cleanup["cleanup_post_state"] == "off"
        assert cleanup["cleanup_trace"] == f"traces/{control_key}_cleanup"
        assert "pre-write trace setup failure" in cleanup["cleanup_reason"]
    elif failure_mode == "pending":
        assert cleanup.get("service_attempted") is not True
        assert cleanup["cleanup_attempted"] is True
        assert api_fake.actions == ["on"]
        assert cleanup.get("cleanup_service_attempted") is not True
        assert cleanup["cleanup_reason"].startswith("fresh same-session")
    elif failure_mode == "ambiguous":
        assert api_fake.actions == ["on", "off", "off"]
        assert cleanup["service_attempted"] is True
        assert cleanup["cleanup_authorized"] is True
        assert cleanup["cleanup_service_attempted"] is True
        assert cleanup["cleanup_outcome"] == "pass"
        assert cleanup["cleanup_post_state"] == "off"
        assert cleanup["outcome"] == "inconclusive"
        assert "after ambiguous write" in cleanup["cleanup_reason"]
    elif failure_mode == "pending_after_restore":
        assert api_fake.actions == ["on", "off", "off"]
        assert cleanup["cleanup_service_attempted"] is True
        assert cleanup["cleanup_post_state"] == "off"
        assert cleanup["cleanup_outcome"] == "inconclusive"
        assert cleanup["cleanup_status"] == "restoration_inconclusive"
    elif failure_mode in {
        "feature_denied_before_restore",
        "feature_denied_at_restore_write",
    }:
        assert api_fake.actions == ["on"]
        assert cleanup.get("cleanup_service_attempted") is not True
        assert cleanup["outcome"] == "inconclusive"
        if failure_mode == "feature_denied_at_restore_write":
            assert cleanup["cleanup_status"] == "restoration_blocked_at_write_boundary"
    else:
        assert api_fake.actions == ["on", "off"]
        assert cleanup["service_attempted"] is True
        assert cleanup["cleanup_authorized"] is True
        assert cleanup.get("cleanup_service_attempted") is not True
        assert cleanup["cleanup_status"] == "restoration_blocked_at_write_boundary"
        assert "after the restoration trace was armed" in cleanup["cleanup_reason"]


def test_car_charger_output_scenario_requires_integration_opt_in(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    class DisabledCarChargerHA:
        origin = "https://ha.example.test"

        def __init__(self) -> None:
            self.actions: list[Any] = []
            self.trace_starts = 0

        def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 3,
                "capabilities": {
                    "write_output_controls": True,
                    "write_settings_controls": True,
                    "car_charger_enabled": False,
                },
            }

        def control_state(self, key: str, entity_id: str) -> dict[str, Any]:
            return {"available": True, "state": "off"}

        def call_control(self, key: str, entity_id: str, value: str) -> None:
            self.actions.append((key, value))

        def websocket(self, commands: list[dict[str, Any]]) -> Any:
            if commands[0]["type"].endswith("/start"):
                self.trace_starts += 1
            raise AssertionError("a disabled car charger must not start a trace")

    output_dir = tmp_path / "car-disabled"
    output_dir.mkdir(mode=0o700)
    api_fake = DisabledCarChargerHA()
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"car_charger": "switch.private_car_charger"},
        config_entry_id="entry-safe",
    )

    result = cli._execute_output_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False,
                route="auto",
                scenario_id="output_car_charger_cycle",
            ),
        ),
        device,
        {},
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    assert result == 2
    assert api_fake.actions == []
    assert api_fake.trace_starts == 0
    assert checkpoint["steps"][0]["reason"] == (
        "live capability or expected pre-state check failed"
    )


@pytest.mark.parametrize("generation", [None, 3.0])
def test_output_preflight_rejects_non_integer_generation_before_authorization(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, generation: Any
) -> None:
    from types import SimpleNamespace

    class InvalidGenerationHA:
        origin = "https://ha.example.test"

        def __init__(self) -> None:
            self.actions: list[Any] = []
            self.control_state_calls = 0
            self.trace_starts = 0

        def hil_capabilities(self, _entry: str) -> dict[str, Any]:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "session_generation": generation,
                "capabilities": {"write_output_controls": True},
            }

        def control_state(self, _key: str, _entity: str) -> dict[str, Any]:
            self.control_state_calls += 1
            return {"available": True, "state": "off"}

        def call_control(self, *args: Any) -> None:
            self.actions.append(args)

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            if commands[0]["type"].endswith("/start"):
                self.trace_starts += 1
            return []

    def reject_authorization(_prompt: str) -> str:
        pytest.fail("invalid session generation must block before authorization")

    monkeypatch.setattr(builtins, "input", reject_authorization)
    api_fake = InvalidGenerationHA()
    output_dir = tmp_path / "invalid-generation"
    output_dir.mkdir(mode=0o700)
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"ac_output": "switch.private_ac"},
        config_entry_id="entry-safe",
    )

    result = cli._execute_output_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False,
                route="auto",
                scenario_id="output_ac_cycle",
            ),
        ),
        device,
        {},
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    assert result == 2
    assert api_fake.control_state_calls == 1
    assert api_fake.actions == []
    assert api_fake.trace_starts == 0
    assert checkpoint["steps"][0]["outcome"] == "inconclusive"
    assert checkpoint["steps"][0]["reason"] == (
        "live capability or expected pre-state check failed"
    )


@pytest.mark.parametrize(
    "failure",
    [
        "changed_state",
        "capabilities",
        "control_state",
        "feature_denied",
        "feature_absent",
        "feature_not_ready",
    ],
)
def test_output_suite_rechecks_pre_state_after_authorization(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str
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
        control_entities={"ac_output": "switch.private_ac"},
    )

    class HA:
        origin = "https://ha.example.test"
        state = "off"
        actions: list[Any] = []
        commands: list[str] = []
        capability_calls = 0
        control_calls = 0

        def hil_capabilities(self, _entry: str) -> dict[str, Any]:
            self.capability_calls += 1
            if failure == "capabilities" and self.capability_calls > 1:
                raise cli.HAAPIError("capability snapshot unavailable")
            result = {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "session_generation": 3,
                "capabilities": {"write_output_controls": True},
            }
            if failure.startswith("feature_"):
                authorized = self.capability_calls == 1
                result.update(
                    {
                        "schema_version": 2,
                        "features": {
                            "ac_output": {
                                "production_authorized": authorized
                                if failure == "feature_denied"
                                else True,
                                "physical_presence": "absent"
                                if failure == "feature_absent"
                                and self.capability_calls > 1
                                else "present",
                                "candidate_hil_eligible": False,
                                "runtime_ready": (
                                    False
                                    if failure == "feature_not_ready"
                                    and self.capability_calls > 1
                                    else True
                                ),
                            }
                        },
                    }
                )
            return result

        def control_state(self, _key: str, _entity: str) -> dict[str, Any]:
            self.control_calls += 1
            if failure == "control_state" and self.control_calls > 1:
                raise cli.HAAPIError("control state unavailable")
            return {"available": True, "state": self.state}

        def call_control(self, *_args: Any) -> None:
            self.actions.append(_args)

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            command = commands[0]
            self.commands.append(command["type"])
            if command["type"].endswith("/start"):
                return [{"schema_version": 2, "capture_id": "capture"}]
            return [{}]

    api = HA()
    output_dir = tmp_path / "run"
    output_dir.mkdir(mode=0o700)

    def authorize(_prompt: str) -> str:
        if failure == "changed_state":
            api.state = "on"  # Simulate another HA actor changing it at the prompt.
        return "1"

    monkeypatch.setattr(builtins, "input", authorize)
    result = cli._execute_output_suite(
        cast(Any, api),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False, route="auto", scenario_id="output_ac_cycle"
            ),
        ),
        device,
        {},
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    assert result == 2
    assert api.actions == []
    assert api.commands == ["allpowers_ble/hil/start", "allpowers_ble/hil/stop"]
    assert checkpoint["steps"][0]["outcome"] == "inconclusive"
    assert "pre-write recheck" in checkpoint["steps"][0]["reason"]
