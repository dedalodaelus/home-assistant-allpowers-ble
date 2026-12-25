"""Runtime capability and safe control eligibility contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.hil import api, cli, discovery, storage
from scripts.hil.revision import parse_capability_version
from custom_components.allpowers_ble.protocol.codec import (
    format_version,
    observed_version,
)


def test_scenario_control_eligibility_requires_fresh_authoritative_capabilities() -> (
    None
):
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        control_entities={
            "ac_output": "switch.renamed_ac",
            "eco_mode": "switch.renamed_eco",
            "car_charger": "switch.renamed_car",
        },
    )

    class Controls:
        @staticmethod
        def control_state(key: str, entity_id: str) -> dict[str, Any]:
            return {"available": True, "state": "off", "options": []}

    capabilities = {
        "connected": True,
        "pending_transaction": False,
        "status_fresh": True,
        "settings_fresh": False,
        "capabilities": {
            "write_output_controls": True,
            "write_settings_controls": True,
            "car_charger_enabled": False,
        },
    }

    result = cli._scenario_controls(cast(Any, Controls()), device, capabilities)

    assert result["ac_output"]["eligible"] is True
    assert result["eco_mode"]["eligible"] is False
    assert result["car_charger"]["eligible"] is False
    assert result["car_charger"]["availability_verified"] is True
    assert result["dc_output"]["available"] is False


def test_scenario_control_read_failure_is_not_verified_unavailability() -> None:
    from scripts.hil.guided import build_tier_plan

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        control_entities={"car_charger": "switch.car_charger"},
    )

    class FailedControlRead:
        @staticmethod
        def control_state(_key: str, _entity_id: str) -> dict[str, Any]:
            raise api.HAAPIError("Home Assistant read failed")

    capabilities = {
        "schema_version": 2,
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "pending_transaction": False,
        "session_generation": 1,
        "capabilities": {"car_charger_enabled": False},
        "features": {"car_charger": {"physical_presence": "unknown"}},
    }

    result = cli._scenario_controls(
        cast(Any, FailedControlRead()), device, capabilities
    )

    assert result["car_charger"]["available"] is False
    assert result["car_charger"]["availability_verified"] is False
    plan = build_tier_plan("gold", capabilities, result, observed_route="active_proxy")
    exclusion = next(
        step for step in plan["steps"] if step["id"] == "car_charger_reversal"
    )
    assert exclusion["action"] == "write"
    assert exclusion["eligibility"] == "blocked"


def test_ambiguous_car_charger_registry_does_not_qualify_as_unavailable(
    allpowers_registry: Any,
) -> None:
    from scripts.hil.guided import build_tier_plan

    entities, devices, entries = allpowers_registry
    car_entities = [
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": entity_id,
            "unique_id": "AA:BB:CC:DD:EE:FF_car_charger",
            "config_entry_id": "secret-entry-1",
            "disabled_by": None,
        }
        for entity_id in ("switch.car_charger", "switch.car_charger_duplicate")
    ]
    (device,) = discovery.find_devices(entities + car_entities, devices, entries)
    assert device.control_entities.get("car_charger") is None
    assert device.ambiguous_controls == {"car_charger"}

    class NoArbitraryRead:
        @staticmethod
        def control_state(*_args: Any) -> Any:
            pytest.fail("ambiguous entities must not be selected for a state read")

    capabilities = {
        "schema_version": 2,
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "pending_transaction": False,
        "session_generation": 1,
        "capabilities": {"car_charger_enabled": False},
        "features": {
            "car_charger": {
                "physical_presence": "unknown",
                "runtime_ready": True,
            }
        },
    }
    controls = cli._scenario_controls(
        cast(Any, NoArbitraryRead()), device, capabilities
    )
    assert controls["car_charger"]["available"] is False
    assert controls["car_charger"]["availability_verified"] is False
    plan = build_tier_plan(
        "gold", capabilities, controls, observed_route="active_proxy"
    )
    exclusion = next(
        step for step in plan["steps"] if step["id"] == "car_charger_reversal"
    )
    assert exclusion["action"] == "write"
    assert exclusion["eligibility"] == "blocked"

    (unambiguous_device,) = discovery.find_devices(entities, devices, entries)
    unambiguous_controls = cli._scenario_controls(
        cast(Any, NoArbitraryRead()), unambiguous_device, capabilities
    )
    assert unambiguous_controls["car_charger"]["availability_verified"] is True


def test_car_charger_exclusion_rechecks_and_persists_live_state(
    tmp_path: Path, allpowers_registry: Any
) -> None:
    from argparse import Namespace

    from scripts.hil.guided import build_tier_plan

    _entities, _devices, _entries = allpowers_registry
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="1.1",
        state_entities={},
        entry_state="loaded",
        control_entities={"car_charger": "switch.car_charger"},
        config_entry_id="private-entry",
    )

    def snapshot(*, enabled: bool, firmware: str = "1.1") -> dict[str, Any]:
        return {
            "schema_version": 2,
            "model": "R600",
            "hardware_revision": "0.3",
            "firmware_revision": firmware,
            "profile": "r600-hw-0.3",
            "verified": True,
            "identity_conflicted": False,
            "connected": True,
            "status_fresh": True,
            "settings_fresh": True,
            "pending_transaction": False,
            "session_generation": 2,
            "capabilities": {"car_charger_enabled": enabled},
            "features": {
                "car_charger": {
                    "physical_presence": "unknown",
                    "runtime_ready": True,
                }
            },
        }

    initial_capabilities = snapshot(enabled=False)
    initial_controls: dict[str, dict[str, Any]] = {
        "car_charger": {
            "available": False,
            "state": None,
            "options": [],
            "availability_verified": True,
            "eligible": False,
            "candidate_eligible": False,
        }
    }
    plan = build_tier_plan(
        "gold", initial_capabilities, initial_controls, observed_route="active_proxy"
    )
    exclusion = next(
        step for step in plan["steps"] if step["id"] == "car_charger_reversal"
    )
    assert exclusion["action"] == "exclude"
    run_id = "live-refresh-run"
    root = storage.write_run(
        tmp_path,
        run_id,
        {},
        {
            "run_id": run_id,
            "runtime_capabilities": initial_capabilities,
            "controls": initial_controls,
            "device": {
                "model": {
                    "value": "R600",
                    "verified": True,
                    "source": "ha_device_registry",
                },
                "hardware_version": {
                    "value": "0.3",
                    "verified": True,
                    "source": "ha_device_registry",
                },
                "firmware_version": {
                    "value": "1.1",
                    "verified": True,
                    "source": "ha_device_registry",
                },
            },
            "test_plan": plan,
        },
    )

    class StateChangesAfterBronze:
        def __init__(self) -> None:
            self.control_reads = 0
            self.writes: list[Any] = []

        @staticmethod
        def discovery() -> Any:
            return (
                [
                    {
                        "device_id": "private-device",
                        "platform": "allpowers_ble",
                        "entity_id": "switch.car_charger",
                        "unique_id": "private_car_charger",
                        "config_entry_id": "private-entry",
                        "disabled_by": None,
                    }
                ],
                [
                    {
                        "id": "private-device",
                        "config_entry_id": "private-entry",
                        "identifiers": [["allpowers_ble", "private-id"]],
                        "model": "R600",
                    }
                ],
                None,
                [
                    {
                        "entry_id": "private-entry",
                        "domain": "allpowers_ble",
                        "state": "loaded",
                    }
                ],
            )

        @staticmethod
        def hil_capabilities(entry_id: str) -> dict[str, Any]:
            assert entry_id == "private-entry"
            return snapshot(enabled=True)

        def control_state(self, _key: str, _entity_id: str) -> dict[str, Any]:
            self.control_reads += 1
            if self.control_reads == 1:
                return {"available": False, "state": None, "options": []}
            return {"available": True, "state": "off", "options": []}

        def call_control(self, *args: Any, **kwargs: Any) -> None:
            self.writes.append((args, kwargs))
            pytest.fail("exclusion preflight must never write to car_charger")

    api_fake = StateChangesAfterBronze()
    result = cli._execute_tier_suite(
        cast(Any, api_fake),
        Namespace(route="active_proxy", output_root=tmp_path, non_interactive=True),
        device,
        {},
        root,
        run_id,
        {**plan, "steps": [exclusion]},
        initial_capabilities,
    )
    execution = json.loads((root / "tier-execution.json").read_text())
    saved_session = json.loads((root / "session.json").read_text())
    saved_exclusion = next(
        step
        for step in saved_session["test_plan"]["steps"]
        if step["id"] == "car_charger_reversal"
    )
    assert result == 2
    assert execution["steps"] == [
        {
            "step_id": "car_charger_reversal",
            "outcome": "blocked",
            "reason": "optional-control exclusion proof is unavailable",
        }
    ]
    assert (
        saved_session["runtime_capabilities"]["capabilities"]["car_charger_enabled"]
        is True
    )
    assert saved_session["controls"]["car_charger"]["available"] is True
    assert saved_exclusion["action"] == "write"
    assert saved_exclusion["safe_disable_proof"] is None
    assert api_fake.writes == []


def test_car_charger_exclusion_blocks_changed_runtime_identity(
    tmp_path: Path, allpowers_registry: Any
) -> None:
    from argparse import Namespace

    from scripts.hil.guided import build_tier_plan

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="1.1",
        state_entities={},
        entry_state="loaded",
        control_entities={"car_charger": "switch.car_charger"},
        config_entry_id="private-entry",
    )
    capabilities = {
        "schema_version": 2,
        "model": "R600",
        "hardware_revision": "0.3",
        "firmware_revision": "1.1",
        "profile": "r600-hw-0.3",
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "pending_transaction": False,
        "session_generation": 2,
        "capabilities": {"car_charger_enabled": False},
        "features": {
            "car_charger": {"physical_presence": "unknown", "runtime_ready": True}
        },
    }
    controls: dict[str, dict[str, Any]] = {
        "car_charger": {
            "available": False,
            "state": None,
            "options": [],
            "availability_verified": True,
            "eligible": False,
            "candidate_eligible": False,
        }
    }
    plan = build_tier_plan(
        "gold", capabilities, controls, observed_route="active_proxy"
    )
    exclusion = next(
        step for step in plan["steps"] if step["id"] == "car_charger_reversal"
    )
    root = storage.write_run(
        tmp_path,
        "changed-identity-run",
        {},
        {
            "run_id": "changed-identity-run",
            "runtime_capabilities": capabilities,
            "controls": controls,
            "device": {
                "model": {
                    "value": "R600",
                    "verified": True,
                    "source": "ha_device_registry",
                },
                "hardware_version": {
                    "value": "0.3",
                    "verified": True,
                    "source": "ha_device_registry",
                },
                "firmware_version": {
                    "value": "1.1",
                    "verified": True,
                    "source": "ha_device_registry",
                },
            },
            "test_plan": plan,
        },
    )

    class ChangedFirmware:
        writes: list[Any] = []

        @staticmethod
        def discovery() -> Any:
            return (
                [
                    {
                        "device_id": "private-device",
                        "platform": "allpowers_ble",
                        "entity_id": "switch.car_charger",
                        "unique_id": "private_car_charger",
                        "config_entry_id": "private-entry",
                        "disabled_by": None,
                    }
                ],
                [
                    {
                        "id": "private-device",
                        "config_entry_id": "private-entry",
                        "identifiers": [["allpowers_ble", "private-id"]],
                        "model": "R600",
                    }
                ],
                None,
                [
                    {
                        "entry_id": "private-entry",
                        "domain": "allpowers_ble",
                        "state": "loaded",
                    }
                ],
            )

        @staticmethod
        def hil_capabilities(_entry_id: str) -> dict[str, Any]:
            return {**capabilities, "firmware_revision": "9.9"}

        @staticmethod
        def control_state(_key: str, _entity_id: str) -> dict[str, Any]:
            return {"available": False, "state": None, "options": []}

        def call_control(self, *args: Any, **kwargs: Any) -> None:
            self.writes.append((args, kwargs))
            pytest.fail("exclusion identity mismatch must never write")

    fake = ChangedFirmware()
    result = cli._execute_tier_suite(
        cast(Any, fake),
        Namespace(route="active_proxy", output_root=tmp_path, non_interactive=True),
        device,
        {},
        root,
        "changed-identity-run",
        {**plan, "steps": [exclusion]},
        capabilities,
    )
    execution = json.loads((root / "tier-execution.json").read_text())
    saved = json.loads((root / "session.json").read_text())
    step = next(
        item
        for item in saved["test_plan"]["steps"]
        if item["id"] == "car_charger_reversal"
    )
    assert result == 2
    assert execution["steps"][0]["outcome"] == "blocked"
    assert execution["steps"][0]["reason"] == (
        "optional-control exclusion proof is unavailable"
    )
    assert step["action"] == "write"
    assert step["eligibility"] == "blocked"
    assert step["safe_disable_proof"] is None
    assert saved["runtime_capabilities"]["firmware_revision"] == "9.9"
    assert fake.writes == []


@pytest.mark.parametrize(
    ("revision", "raw", "connected", "fresh", "expected"),
    [
        ("0.2", 0x02, True, True, ("0.2", 0x02)),
        ("0xF1", 0xF1, True, True, ("0xF1", 0xF1)),
        (None, 0xF1, True, True, (None, None)),
        ("0.0", 0, True, True, (None, None)),
        (None, None, True, True, (None, None)),
        ("0xF1", 0xF1, False, True, (None, None)),
        ("0xF1", 0xF1, True, False, (None, None)),
        ("0xF1", 0xF2, True, True, None),
        ("2.1", 21, True, True, None),
        ("0x01", 0x01, True, True, None),
        ("0.1", True, True, True, None),
        ("0.1", 1.0, True, True, None),
        ("0.1", 256, True, True, None),
        ("0.1", None, True, True, None),
        ("0xf1", 0xF1, True, True, None),
        ("192.168.1.25", 0xF1, True, True, None),
    ],
)
def test_capability_snapshot_is_strict_and_discards_unrecognized_fields(
    monkeypatch: pytest.MonkeyPatch,
    revision: str | None,
    raw: object,
    connected: bool,
    fresh: bool,
    expected: tuple[str | None, int | None] | None,
) -> None:
    """Normalize the admin-only reply without retaining IDs or unknown fields."""
    client = api.HAClient("http://127.0.0.1:8123", "token")
    response: dict[str, Any] = {
        "schema_version": 1,
        "model": "R600",
        "profile": "r600-hw-0.3",
        "classification": "verified",
        "verified": True,
        "identity_conflicted": False,
        "hardware_revision": "0.3",
        "raw_hardware_revision": 3,
        "firmware_revision": revision,
        "raw_firmware_revision": raw,
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": True,
            "write_settings_controls": True,
            "write_settings_keepalive": True,
            "car_charger_enabled": False,
        },
        "connected": connected,
        "status_fresh": True,
        "settings_fresh": fresh,
        "session_generation": 4,
        "observed_route": "active_proxy",
        "status_notification_count": 12,
        "pending_transaction": False,
        "entry_id": "private-entry",
        "raw_address": "AA:BB:CC:DD:EE:FF",
    }
    calls: list[Any] = []

    def websocket(commands: list[dict[str, str]]) -> list[dict[str, Any]]:
        calls.append(commands)
        return [response]

    monkeypatch.setattr(client, "websocket", websocket)

    if expected is None:
        with pytest.raises(api.HAAPIError, match="Malformed HIL version metadata"):
            client.hil_capabilities("entry-123")
        return
    normalized = client.hil_capabilities("entry-123")

    assert calls == [
        [{"type": "allpowers_ble/hil/capabilities", "entry_id": "entry-123"}]
    ]
    assert normalized["model"] == "R600"
    assert normalized["session_generation"] == 4
    assert normalized["observed_route"] == "active_proxy"
    assert normalized["status_notification_count"] == 12
    assert (
        normalized["firmware_revision"],
        normalized["raw_firmware_revision"],
    ) == expected
    assert "entry_id" not in normalized
    assert "raw_address" not in normalized


def test_standalone_live_version_contract_matches_codec_for_every_byte() -> None:
    for raw in range(256):
        canonical = format_version(raw)
        observed = observed_version(canonical, raw)
        assert observed == (canonical if raw else None)
        assert parse_capability_version(canonical, raw) == (observed, raw or None)
        with pytest.raises(api.HAAPIError, match="Malformed HIL version metadata"):
            parse_capability_version(format_version((raw + 1) % 256), raw)


def test_capability_snapshot_rejects_unsafe_model_and_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = api.HAClient("http://127.0.0.1:8123", "token")
    monkeypatch.setattr(
        client,
        "websocket",
        lambda commands: [
            {
                "schema_version": 1,
                "model": "R600 AA:BB:CC:DD:EE:FF",
                "profile": "r600-hw-0.3",
                "classification": "verified",
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "settings_fresh": True,
                "capabilities": {},
            }
        ],
    )

    with pytest.raises(api.HAAPIError):
        client.hil_capabilities("entry-123")


@pytest.mark.parametrize(
    "observed_route", ["active_proxy", "local_adapter", "unverified"]
)
def test_reconnect_instructions_follow_only_observed_route(
    capsys: pytest.CaptureFixture[str], observed_route: str
) -> None:
    from scripts.hil.recovery import _print_reconnect_instructions

    _print_reconnect_instructions(observed_route)
    output = capsys.readouterr().out
    assert f"observed route: {observed_route}" in output
    if observed_route == "active_proxy":
        assert "ESPHome Bluetooth Proxy unavailable" in output
        assert "Do not turn off the station" in output
    elif observed_route == "local_adapter":
        assert "Physical USB removal is not required" in output
        assert "power off" in output and "power on" in output
        assert "disrupts every device" in output
    else:
        assert "route is not verified" in output
        assert "do not infer a route from --route" in output


@pytest.mark.parametrize(
    ("expected_route", "actual_route", "matches"),
    [
        ("active_proxy", "active_proxy", True),
        ("active_proxy", "local_adapter", False),
        ("local_adapter", "active_proxy", False),
        ("unverified", "local_adapter", False),
    ],
)
def test_manual_reconnect_requires_same_observed_route(
    expected_route: str, actual_route: str, matches: bool
) -> None:
    from scripts.hil.recovery import _route_recovered_on_same_lane

    assert _route_recovered_on_same_lane(expected_route, actual_route) is matches


@pytest.mark.parametrize("observed_route", [None, [], {}, "mixed", True])
def test_capability_snapshot_rejects_malformed_observed_route(
    monkeypatch: pytest.MonkeyPatch, observed_route: Any
) -> None:
    client = api.HAClient("http://127.0.0.1:8123", "token")
    monkeypatch.setattr(
        client,
        "websocket",
        lambda commands: [
            {
                "schema_version": 1,
                "model": "R600",
                "profile": "r600-hw-0.3",
                "classification": "verified",
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 4,
                "observed_route": observed_route,
                "pending_transaction": False,
                "capabilities": {
                    "read_telemetry": True,
                    "write_output_controls": True,
                    "write_settings_controls": True,
                    "write_settings_keepalive": True,
                    "car_charger_enabled": False,
                },
            }
        ],
    )

    with pytest.raises(api.HAAPIError, match="observed route"):
        client.hil_capabilities("entry-123")


@pytest.mark.parametrize("count", [True, -1, 1_000_000_001])
def test_capability_snapshot_rejects_malformed_status_notification_count(
    monkeypatch: pytest.MonkeyPatch, count: int | bool
) -> None:
    client = api.HAClient("http://127.0.0.1:8123", "token")
    response = {
        "schema_version": 1,
        "model": "R600",
        "profile": "r600-hw-0.3",
        "classification": "verified",
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "session_generation": 1,
        "status_notification_count": count,
        "pending_transaction": False,
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": True,
            "write_settings_controls": True,
            "write_settings_keepalive": True,
            "car_charger_enabled": False,
        },
    }
    monkeypatch.setattr(client, "websocket", lambda _commands: [response])
    with pytest.raises(api.HAAPIError, match="status notification count"):
        client.hil_capabilities("entry-123")


def test_capability_snapshot_accepts_strict_v2_feature_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = api.HAClient("http://127.0.0.1:8123", "token")
    response = {
        "schema_version": 2,
        "model": "R600",
        "profile": "r600-hw-0.3",
        "classification": "verified",
        "verified": True,
        "identity_conflicted": False,
        "hardware_revision": "0.3",
        "raw_hardware_revision": 3,
        "firmware_revision": None,
        "raw_firmware_revision": None,
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": True,
            "write_settings_controls": True,
            "write_settings_keepalive": True,
            "car_charger_enabled": False,
        },
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "session_generation": 1,
        "pending_transaction": False,
        "output_states": {
            "ac_output": False,
            "dc_output": None,
            "light_output": True,
        },
        "features": {
            name: {
                "physical_presence": "unknown",
                "production_authorized": True,
                "candidate_hil_eligible": False,
                "runtime_ready": True,
            }
            for name in (
                "ac_output",
                "dc_output",
                "light_output",
                "eco_mode",
                "work_mode",
                "eco_timeout",
                "car_charger",
                "telemetry",
            )
        },
    }
    monkeypatch.setattr(client, "websocket", lambda _commands: [response])
    normalized = client.hil_capabilities("entry-123")
    assert normalized["features"]["ac_output"]["runtime_ready"] is True
    assert normalized["output_states"] == {
        "ac_output": False,
        "dc_output": None,
        "light_output": True,
    }


@pytest.mark.parametrize(
    ("model", "profile"),
    [
        ("AP R1500 LITE", "ap-r1500-lite-hw-0.1-evidence"),
        ("S300", "ap-s300-evidence"),
    ],
)
def test_capability_snapshot_accepts_read_only_models_and_redacts_identity(
    monkeypatch: pytest.MonkeyPatch, model: str, profile: str
) -> None:
    client = api.HAClient("http://127.0.0.1:8123", "token")
    names = (
        "ac_output",
        "dc_output",
        "light_output",
        "eco_mode",
        "work_mode",
        "eco_timeout",
        "car_charger",
        "telemetry",
    )
    response = {
        "schema_version": 2,
        "model": model,
        "profile": profile,
        "classification": "experimental_read_only",
        "verified": False,
        "identity_conflicted": False,
        "hardware_revision": "0.1",
        "raw_hardware_revision": 1,
        "firmware_revision": None,
        "raw_firmware_revision": None,
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": False,
            "write_settings_controls": False,
            "write_settings_keepalive": False,
            "car_charger_enabled": False,
        },
        "features": {
            name: {
                "physical_presence": "absent" if name == "light_output" else "present",
                "production_authorized": False,
                "candidate_hil_eligible": False,
                "runtime_ready": True,
            }
            for name in names
        },
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "session_generation": 1,
        "pending_transaction": False,
        "raw_address": "AA:BB:CC:DD:EE:FF",
    }
    monkeypatch.setattr(client, "websocket", lambda _commands: [response])
    normalized = client.hil_capabilities("entry-123")
    assert normalized["model"] == model
    assert normalized["features"]["light_output"]["physical_presence"] == "absent"
    assert not normalized["features"]["ac_output"]["production_authorized"]
    assert not normalized["features"]["dc_output"]["production_authorized"]
    assert "raw_address" not in normalized
