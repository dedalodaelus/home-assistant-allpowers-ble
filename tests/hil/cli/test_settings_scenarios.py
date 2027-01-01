"""Settings scenario preflight and restoration contracts."""

from __future__ import annotations
import json
from typing import Any, cast
import builtins
import pytest
from scripts.hil import api, cli


def test_settings_observation_covers_full_confirmation_window() -> None:
    from types import SimpleNamespace

    from scripts.hil.settings_write import _observe_settings_target

    clock = [0.0]
    polls: list[float] = []

    class SilentSettingsHA:
        def hil_capabilities(self, _entry_id: str) -> dict[str, Any]:
            polls.append(clock[0])
            return {"session_generation": 9, "connected": True}

        def control_state(self, _key: str, _entity_id: str) -> dict[str, Any]:
            return {"available": True, "state": "off", "options": ["off", "on"]}

    services = SimpleNamespace(
        monotonic=lambda: clock[0],
        sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )
    row: dict[str, Any] = {}
    _observe_settings_target(
        cast(Any, SilentSettingsHA()),
        "entry-safe",
        "eco_mode",
        "switch.private_eco_mode",
        9,
        "on",
        row,
        cast(Any, services),
    )

    assert clock[0] == 61.0
    assert len(polls) >= 60
    assert polls[-1] >= 60.0


@pytest.mark.parametrize(
    ("scenario_id", "control_key", "initial", "options"),
    [
        ("settings_eco_mode", "eco_mode", "off", ["off", "on"]),
        ("settings_eco_mode", "eco_mode", "on", ["off", "on"]),
        (
            "settings_work_mode",
            "work_mode",
            "mute",
            ["mute", "standard", "fast"],
        ),
        (
            "settings_work_mode",
            "work_mode",
            "fast",
            ["mute", "standard", "fast"],
        ),
        (
            "settings_eco_timeout",
            "eco_timeout",
            "six_hours",
            ["one_hour", "two_hours", "four_hours", "six_hours"],
        ),
    ],
)
def test_settings_scenarios_restore_original_option_with_fresh_evidence(
    monkeypatch: Any,
    tmp_path: Any,
    scenario_id: Any,
    control_key: Any,
    initial: Any,
    options: Any,
) -> None:
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    class SettingsHA:
        origin = "https://ha.example.test"

        def __init__(self: Any) -> None:
            self.state = initial
            self.actions: list[tuple[Any, ...]] = []
            self.capture = 0

        def hil_capabilities(self: Any, entry_id: Any) -> Any:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 9,
                "capabilities": {"write_settings_controls": True},
            }

        def control_state(self: Any, key: Any, entity_id: Any) -> Any:
            del key, entity_id
            return (
                api.HAClient.control_state(
                    cast(Any, self), control_key, f"switch.private_{control_key}"
                )
                if control_key == "eco_mode"
                else api.HAClient.control_state(
                    cast(Any, self), control_key, f"select.private_{control_key}"
                )
            )

        def entity_state(self: Any, entity_id: Any) -> Any:
            del entity_id
            attributes = {"options": options} if control_key != "eco_mode" else {}
            return {"state": self.state, "attributes": attributes}

        def call_control(self: Any, key: Any, entity_id: Any, value: Any) -> Any:
            self.actions.append((key, value))
            self.state = value

        def websocket(self: Any, commands: Any) -> Any:
            command = commands[0]
            if command["type"].endswith("/start"):
                self.capture += 1
                return [{"schema_version": 2, "capture_id": f"settings-{self.capture}"}]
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

    api_fake = SettingsHA()
    output_dir = tmp_path / scenario_id
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={control_key: f"select.private_{control_key}"},
        config_entry_id="entry-safe",
    )
    inputs = iter(("1", "1", "1", "1"))
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(inputs))
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        cli,
        "correlate_transaction",
        lambda trace, **kwargs: {"transaction_id": trace["capture_id"]},
    )

    def save_trace(trace_dir: Any, trace: Any) -> Any:
        (trace_dir / "trace.json").write_text(json.dumps(trace))

    monkeypatch.setattr(cli, "_save_private_trace", save_trace)
    result = cli._execute_settings_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False, route="auto", scenario_id=scenario_id
            ),
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    assert result == 0
    first_target = (
        "off"
        if control_key == "eco_mode" and initial == "on"
        else "on"
        if control_key == "eco_mode"
        else "standard"
        if control_key == "work_mode"
        else "two_hours"
    )
    assert api_fake.actions == [(control_key, first_target), (control_key, initial)]
    preflight = checkpoint["steps"][0]
    assert preflight["step_id"] == "settings_preflight"
    assert preflight["current_value"] == initial
    assert preflight["first_transition"] == first_target
    assert preflight["restoration_value"] == initial
    assert [step["outcome"] for step in checkpoint["steps"][-2:]] == ["pass", "pass"]
    assert api_fake.state == initial


@pytest.mark.parametrize(
    ("scenario_id", "control_key", "value", "options"),
    [
        ("settings_work_mode", "work_mode", "standard", ["mute", "standard", "fast"]),
        (
            "settings_eco_timeout",
            "eco_timeout",
            "two_hours",
            ["one_hour", "two_hours", "four_hours"],
        ),
    ],
)
def test_settings_preflight_skips_matching_select_without_inventing_alternative(
    monkeypatch: Any,
    tmp_path: Any,
    capsys: Any,
    scenario_id: Any,
    control_key: Any,
    value: Any,
    options: Any,
) -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    services_factory = cli._suite_services
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(
            services_factory(),
            prompt=lambda _message, **_kwargs: (_ for _ in ()).throw(
                AssertionError("prompted")
            ),
        ),
    )

    class MatchingSettingsHA:
        origin = "https://ha.example.test"

        def hil_capabilities(self: Any, _entry_id: Any) -> Any:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 9,
                "capabilities": {"write_settings_controls": True},
            }

        def control_state(self: Any, _key: Any, _entity_id: Any) -> Any:
            return {"available": True, "state": value, "options": options}

        def call_control(self: Any, *_args: Any) -> Any:
            raise AssertionError("matching setting must not be written")

    output_dir = tmp_path / scenario_id
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={control_key: f"select.private_{control_key}"},
        config_entry_id="entry-safe",
    )
    result = cli._execute_settings_suite(
        cast(Any, MatchingSettingsHA()),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False, route="auto", scenario_id=scenario_id
            ),
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )
    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    preflight = checkpoint["steps"][0]
    assert result == 2
    assert preflight["outcome"] == "skipped"
    assert preflight["current_value"] == value
    assert preflight["first_transition"] is None
    assert "no safe alternative is declared" in preflight["reason"]
    assert preflight["restoration_value"] == value
    assert "no safe alternative" in capsys.readouterr().out


def test_settings_preflight_records_declined_authorization_without_write(
    monkeypatch: Any, tmp_path: Any
) -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    services_factory = cli._suite_services
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(services_factory(), prompt=lambda _message, **_kwargs: "no"),
    )

    class DeclinedSettingsHA:
        origin = "https://ha.example.test"
        actions = []

        def hil_capabilities(self: Any, _entry_id: Any) -> Any:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 9,
                "capabilities": {"write_settings_controls": True},
            }

        def control_state(self: Any, _key: Any, _entity_id: Any) -> Any:
            return {"available": True, "state": "off", "options": ["off", "on"]}

        def call_control(self: Any, *args: Any) -> Any:
            self.actions.append(args)

    output_dir = tmp_path / "declined"
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"eco_mode": "switch.private_eco_mode"},
        config_entry_id="entry-safe",
    )
    api_fake = DeclinedSettingsHA()
    result = cli._execute_settings_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False, route="auto", scenario_id="settings_eco_mode"
            ),
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )
    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    preflight = checkpoint["steps"][0]
    assert result == 2
    assert api_fake.actions == []
    assert preflight["authorization"] == "declined"
    assert "no write attempted" in preflight["reason"]


@pytest.mark.parametrize(
    ("cleanup_state", "trace_unavailable"),
    [
        ("safe", False),
        ("unchanged", False),
        ("pending", False),
        ("pending_after_restore", False),
        ("generation", False),
        ("race_after_cleanup_trace", False),
        ("safe", True),
        ("feature_denied", False),
    ],
)
def test_ambiguous_settings_write_restores_only_with_fresh_idle_same_session(
    monkeypatch: Any, tmp_path: Any, cleanup_state: Any, trace_unavailable: Any
) -> None:
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    class AmbiguousSettingsHA:
        origin = "https://ha.example.test"

        def __init__(self: Any) -> None:
            self.state = "off"
            self.actions: list[tuple[Any, ...]] = []
            self.pending = False
            self.generation = 9
            self.captures = 0
            self.capability_calls = 0

        def hil_capabilities(self: Any, entry_id: Any) -> Any:
            self.capability_calls += 1
            result = {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": self.pending,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": self.generation,
                "capabilities": {"write_settings_controls": True},
            }
            if cleanup_state == "feature_denied":
                result.update(
                    {
                        "schema_version": 2,
                        "features": {
                            "eco_mode": {
                                "production_authorized": self.capability_calls < 5,
                                "physical_presence": "present",
                                "candidate_hil_eligible": False,
                                "runtime_ready": True,
                            }
                        },
                    }
                )
            return result

        def control_state(self: Any, key: Any, entity_id: Any) -> Any:
            del key, entity_id
            return {
                "available": self.state in {"off", "on"},
                "state": self.state if self.state in {"off", "on"} else None,
                "options": ["off", "on"],
            }

        def call_control(self: Any, key: Any, entity_id: Any, value: Any) -> Any:
            self.actions.append((key, value))
            if value == "on":
                if cleanup_state == "unchanged":
                    raise cli.HAAPIError("service acknowledgement lost")
                self.state = "on"
                if cleanup_state == "pending":
                    self.pending = True
                elif cleanup_state == "generation":
                    self.generation += 1
                raise cli.HAAPIError("service acknowledgement lost")
            self.state = value
            if value == "off" and cleanup_state == "pending_after_restore":
                self.pending = True

        def websocket(self: Any, commands: Any) -> Any:
            command = commands[0]
            if command["type"].endswith("/start"):
                self.captures += 1
                if self.captures == 2 and cleanup_state == "race_after_cleanup_trace":
                    self.state = "off"
                return [
                    {"schema_version": 2, "capture_id": f"ambiguous-{self.captures}"}
                ]
            if trace_unavailable:
                raise cli.HAAPIError("capture could not be finalized")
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

    api_fake = AmbiguousSettingsHA()
    output_dir = tmp_path / f"{cleanup_state}-{trace_unavailable}"
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"eco_mode": "switch.private_eco_mode"},
        config_entry_id="entry-safe",
    )
    answers = iter(("1", "1", "1") if trace_unavailable else ("1", "3", "1", "1"))
    clock = [10_000.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(answers))
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        cli,
        "correlate_transaction",
        lambda trace, **kwargs: {"transaction_id": trace["capture_id"]},
    )
    monkeypatch.setattr(
        cli,
        "_save_private_trace",
        lambda trace_dir, trace: (trace_dir / "trace.json").write_text(
            json.dumps(trace)
        ),
    )

    result = cli._execute_settings_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False,
                route="auto",
                scenario_id="settings_eco_mode",
            ),
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    change = next(
        step for step in checkpoint["steps"] if step["step_id"] == "eco_mode_on"
    )
    assert result == 2
    assert change["service_attempted"] is True
    assert change["post_state"] == ("off" if cleanup_state == "unchanged" else "on")
    if cleanup_state == "safe":
        restoration = next(
            step
            for step in checkpoint["steps"]
            if step["step_id"] == "restore_after_ambiguous_write"
        )
        assert api_fake.actions == [("eco_mode", "on"), ("eco_mode", "off")]
        assert change["cleanup_status"] == (
            "restoration_inconclusive" if trace_unavailable else "restoration_confirmed"
        )
        assert restoration["outcome"] == (
            "inconclusive" if trace_unavailable else "pass"
        )
    elif cleanup_state == "feature_denied":
        assert api_fake.actions == [("eco_mode", "on")]
        assert change["cleanup_status"] == "manual_inspection_required"
        assert api_fake.state == "on"
    elif cleanup_state == "race_after_cleanup_trace":
        assert api_fake.actions == [("eco_mode", "on")]
        assert change["cleanup_status"] == "restoration_inconclusive"
        restoration = next(
            step
            for step in checkpoint["steps"]
            if step["step_id"] == "restore_after_ambiguous_write"
        )
        assert restoration.get("service_attempted") is not True
        assert "changed after trace start" in restoration["reason"]
    elif cleanup_state == "pending_after_restore":
        assert api_fake.actions == [("eco_mode", "on"), ("eco_mode", "off")]
        assert change["cleanup_status"] == "restoration_inconclusive"
        restoration = next(
            step
            for step in checkpoint["steps"]
            if step["step_id"] == "restore_after_ambiguous_write"
        )
        assert restoration["outcome"] == "inconclusive"
        assert api_fake.state == "off"
    elif cleanup_state == "unchanged":
        assert api_fake.actions == [("eco_mode", "on")]
        assert change["cleanup_status"] == "original_state_confirmed_no_restore_needed"
        assert api_fake.state == "off"
    else:
        assert api_fake.actions == [("eco_mode", "on")]
        assert change["cleanup_status"] == "manual_inspection_required"
        assert change["cleanup_reason"].startswith("fresh same-session state")


@pytest.mark.parametrize(
    ("supported", "settings_fresh", "expected_outcome"),
    [
        (True, False, "inconclusive"),
        (False, True, "not_applicable"),
    ],
)
def test_settings_schema_v2_distinguishes_runtime_staleness_from_unsupported(
    monkeypatch: Any,
    tmp_path: Any,
    supported: Any,
    settings_fresh: Any,
    expected_outcome: Any,
) -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    services_factory = cli._suite_services
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(
            services_factory(),
            prompt=lambda _message, **_kwargs: (_ for _ in ()).throw(
                AssertionError("blocked preflight must not prompt")
            ),
        ),
    )

    class SchemaV2SettingsHA:
        origin = "https://ha.example.test"

        def __init__(self: Any) -> None:
            self.actions: list[tuple[Any, ...]] = []

        def hil_capabilities(self: Any, _entry_id: Any) -> Any:
            return {
                "schema_version": 2,
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": settings_fresh,
                "session_generation": 9,
                "features": {
                    "eco_mode": {
                        "production_authorized": supported,
                        "physical_presence": "present",
                        "candidate_hil_eligible": False,
                        "runtime_ready": False,
                    }
                },
            }

        def control_state(self: Any, _key: Any, _entity_id: Any) -> Any:
            return {"available": True, "state": "off", "options": ["off", "on"]}

        def call_control(self: Any, *args: Any) -> Any:
            self.actions.append(args)

    output_dir = tmp_path / f"schema-v2-{supported}-{settings_fresh}"
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"eco_mode": "switch.private_eco_mode"},
        config_entry_id="entry-safe",
    )
    api_fake = SchemaV2SettingsHA()
    result = cli._execute_settings_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False, route="auto", scenario_id="settings_eco_mode"
            ),
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )
    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    preflight = checkpoint["steps"][0]
    assert result == 2
    assert api_fake.actions == []
    assert preflight["outcome"] == expected_outcome
    if supported:
        assert "stale" in preflight["reason"]
    else:
        assert "explicitly unsupported or unauthorized" in preflight["reason"]
