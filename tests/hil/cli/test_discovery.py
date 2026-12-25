"""HIL device registry and discovery contracts."""

from __future__ import annotations

import pytest

from scripts.hil import api, discovery
from scripts.hil.model import is_public_model
from custom_components.allpowers_ble.device_client.model_support import identify_model
from tests.hil.support.cli_fixtures import RegistryData


def test_registry_selects_by_integration_owner_not_vendor_name(
    allpowers_registry: RegistryData,
) -> None:
    entities, devices, entries = allpowers_registry
    choices = discovery.find_devices(entities, devices, entries)
    assert len(choices) == 1
    assert choices[0].model == "R600"
    assert choices[0].hardware == "0.3"
    assert choices[0].state_entities["battery"] == "sensor.my_name_battery"
    assert discovery.choose_device(choices, None, non_interactive=True) is choices[0]


def test_discovery_without_optional_config_entries(
    allpowers_registry: RegistryData,
) -> None:
    entities, devices, _ = allpowers_registry
    choices = discovery.find_devices(entities, devices, None)
    assert [device.model for device in choices] == ["R600"]


def test_discovery_ignores_registry_entries_with_contradictory_ownership(
    allpowers_registry: RegistryData,
) -> None:
    entities, devices, _ = allpowers_registry
    wrong_entry = [{"entry_id": "foreign-entry", "domain": "allpowers_ble"}]
    assert discovery.find_devices(entities, devices, wrong_entry) == []


def test_discovery_ignores_disabled_ambiguous_and_spoofed_entities(
    allpowers_registry: RegistryData,
) -> None:
    entities, devices, entries = allpowers_registry
    entities = list(entities)
    entities.append(
        {
            "platform": "allpowers_ble",
            "device_id": "secret-device-id-012345",
            "entity_id": "sensor.duplicate_battery",
            "unique_id": "another_battery",
            "disabled_by": None,
        }
    )
    entities.append(
        {
            "platform": "allpowers_ble",
            "device_id": "secret-device-id-012345",
            "entity_id": "sensor.disabled_input_power",
            "unique_id": "another_input_power",
            "disabled_by": "integration",
        }
    )
    choices = discovery.find_devices(entities, devices, entries)
    assert "battery" not in choices[0].state_entities
    assert "input_power" not in choices[0].state_entities


def test_unknown_models_and_firmware_never_reveal_device_supplied_strings() -> None:
    assert discovery.safe_model("R600 AA:BB:CC:DD:EE:FF") == "unknown"
    assert discovery.safe_version("0.2 secret-name") is None
    assert discovery.safe_model("S300") == "S300"
    assert discovery.safe_model("AP R1500 LITE") == "AP R1500 LITE"
    assert discovery.safe_model("BLE power station") == "unknown"
    assert discovery.safe_model("AP R1500 LITE CE3A") == "unknown"
    assert discovery.safe_model("AP R1500 LITE AA:BB:CC:DD:EE:FF") == "unknown"
    assert discovery.safe_version("0.2") == "0.2"
    assert discovery.safe_version("0xF1") == "0xF1"
    assert discovery.safe_version("0x03") == "0x03"
    assert discovery.safe_version("0Xf1") == "0xF1"
    assert discovery.safe_version("0xF1 secret") is None
    assert discovery.safe_version("0xAABBCCDD") is None
    assert discovery.safe_version("0x") is None
    assert discovery.safe_version("0xGG") is None


@pytest.mark.parametrize(
    "model",
    [
        "R600",
        "VOLIX P1800",
        "AP R1500 LITE",
        "S700 V2.0",
        "BLE power station",
        "S500",
        "S700",
        "S300",
    ],
)
def test_public_model_predicate_accepts_only_declared_names_and_ascii_s_families(
    model: str,
) -> None:
    assert is_public_model(model)


@pytest.mark.parametrize(
    "model",
    [
        "AP R1500 LITE CE3A",
        "AP R1500 LITE V2",
        "r600",
        "S٣٠٠",
        "S30",
        "S12345",
        "AA:BB:CC:DD:EE:FF",
    ],
)
def test_public_model_predicate_rejects_aliases_suffixes_and_non_ascii_digits(
    model: str,
) -> None:
    assert not is_public_model(model)


@pytest.mark.parametrize(
    ("advertised_name", "hardware_version", "raw_hardware_version", "expected"),
    [
        ("ALLPOWERS R600", "0.3", 0x03, "R600"),
        ("VOLIX P1800", "0.3", 0x03, "VOLIX P1800"),
        ("AP R1500 LITE", "0.1", 0x01, "AP R1500 LITE"),
        ("AP S300", None, None, "S300"),
        ("AP S500", None, None, "S500"),
        ("AP S700", None, None, "S700"),
        ("AP S9999", None, None, "S9999"),
        ("ALLPOWERS unidentified", None, None, "BLE power station"),
        ("unidentified service candidate", None, None, "BLE power station"),
    ],
)
def test_runtime_model_projection_is_accepted_by_standalone_model_contract(
    advertised_name: str,
    hardware_version: str | None,
    raw_hardware_version: int | None,
    expected: str,
) -> None:
    support = identify_model(
        advertised_name,
        hardware_version=hardware_version,
        raw_hardware_version=raw_hardware_version,
    )
    assert support.model == expected
    assert is_public_model(support.model)


def test_multiple_device_selection_requires_index_in_noninteractive_mode() -> None:
    choices = [
        discovery.Device("secret-id-1", "R600", "0.3", None, {}),
        discovery.Device("secret-id-2", "R600", "0.3", None, {}),
    ]
    with pytest.raises(api.HAAPIError, match="Multiple devices"):
        discovery.choose_device(choices, None, non_interactive=True)
    with pytest.raises(api.HAAPIError, match="ambiguous"):
        discovery.choose_device(choices, "R600", non_interactive=True)
    assert discovery.choose_device(choices, "2", non_interactive=True) is choices[1]
    with pytest.raises(api.HAAPIError):
        discovery.choose_device([], "1", non_interactive=True)
