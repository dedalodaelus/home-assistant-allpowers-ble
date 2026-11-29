"""Registry migration preflight, preservation, and replacement tests."""

from types import SimpleNamespace
from typing import Any

import pytest

from homeassistant.exceptions import HomeAssistantError

from custom_components.allpowers_ble import registry
from custom_components.allpowers_ble.const import (
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_REGISTRY_ID,
    CONF_REPLACE_DEVICE,
    DOMAIN,
)
from tests.helpers import FakeHass
from tests.test_init import make_entry


class RegistryFake:
    def __init__(self) -> None:
        self.entities: dict[str, Any] = {}
        self.devices: dict[str, Any] = {}
        self.device_updates: list[tuple[str, dict[str, Any]]] = []

    def async_get_entity_id(self, domain: str, platform: str, unique_id: str):
        return next(
            (
                entity.entity_id
                for entity in self.entities.values()
                if (entity.domain, entity.platform, entity.unique_id)
                == (domain, platform, unique_id)
            ),
            None,
        )

    def async_get_device_by_identifier(self, identifier, config_entry_id):
        return next(
            (
                device
                for device in self.devices.values()
                if config_entry_id in _device_entry_ids(device)
                and identifier in device.identifiers
            ),
            None,
        )

    def async_get_device_by_connection(self, connection, config_entry_id):
        return next(
            (
                device
                for device in self.devices.values()
                if config_entry_id in _device_entry_ids(device)
                and connection in device.connections
            ),
            None,
        )

    def async_update_entity(self, entity_id: str, *, new_unique_id: str):
        self.entities[entity_id].unique_id = new_unique_id

    def async_update_device(self, device_id: str, **kwargs):
        self.device_updates.append((device_id, kwargs))
        device = self.devices[device_id]
        if "new_identifiers" in kwargs:
            device.identifiers = kwargs["new_identifiers"]
        if "new_connections" in kwargs:
            device.connections = kwargs["new_connections"]
        if "remove_config_entry_id" in kwargs:
            device.config_entries.discard(kwargs["remove_config_entry_id"])

    def async_remove(self, entity_id: str):
        del self.entities[entity_id]

    def async_remove_device(self, device_id: str):
        device = self.devices.pop(device_id)
        assert device.connections == set()
        assert device.identifiers == {(DOMAIN, f"retired_{device_id}")}


@pytest.fixture
def registries(monkeypatch: pytest.MonkeyPatch):
    fake = RegistryFake()
    monkeypatch.setattr(registry.er, "async_get", lambda hass: fake)
    monkeypatch.setattr(registry.dr, "async_get", lambda hass: fake)
    monkeypatch.setattr(
        registry.er,
        "async_entries_for_config_entry",
        lambda reg, entry_id: [
            entity
            for entity in reg.entities.values()
            if entity.config_entry_id == entry_id
        ],
    )
    monkeypatch.setattr(
        registry.dr,
        "async_entries_for_config_entry",
        lambda reg, entry_id: [
            device
            for device in reg.devices.values()
            if entry_id in _device_entry_ids(device)
        ],
    )
    return fake


def entity(unique_id: str, *, entry_id: str = "entry-id", platform: str = DOMAIN):
    return SimpleNamespace(
        entity_id=f"sensor.{unique_id}",
        unique_id=unique_id,
        domain="sensor",
        platform=platform,
        config_entry_id=entry_id,
    )


def _device_entry_ids(device) -> set[str]:
    config_entry_id = getattr(device, "config_entry_id", None)
    if config_entry_id is not None:
        return {config_entry_id}
    return set(device.config_entries)


def device(identifier: str, *, address: str = "A", entry_id: str = "entry-id"):
    return SimpleNamespace(
        id=identifier,
        identifiers={(DOMAIN, identifier)},
        connections={("bluetooth", address)},
        config_entry_id=entry_id,
        config_entries={entry_id},
        name_by_user=None,
        area_id=None,
    )


@pytest.mark.parametrize(
    "collision",
    [
        "none",
        "entity",
        "foreign_platform",
        "stale_entity",
        "identifier",
        "connection",
        "extra_device",
    ],
)
def test_preflight_detects_conflicts_without_mutating_records(registries, collision):
    entry = make_entry()
    entry.data.update({CONF_PREVIOUS_REGISTRY_ID: "A", CONF_REGISTRY_ID: "B"})
    source = entity("A_battery")
    registries.entities[source.entity_id] = source
    source_device = device("A")
    registries.devices[source_device.id] = source_device
    if collision in ("entity", "foreign_platform", "stale_entity"):
        other = entity(
            "C_battery"
            if collision == "stale_entity"
            else "B_battery"
            if collision != "foreign_platform"
            else "other",
            entry_id="other-entry" if collision == "entity" else entry.entry_id,
            platform="other" if collision == "foreign_platform" else DOMAIN,
        )
        registries.entities[other.entity_id] = other
    if collision in ("identifier", "connection", "extra_device"):
        other_device = device(
            "B" if collision == "identifier" else "extra",
            address="B" if collision == "connection" else "extra",
        )
        registries.devices[other_device.id] = other_device
    assert registry.async_registry_transition_conflicts(
        FakeHass(), entry, "B", "B"
    ) == (collision not in ("none", "foreign_platform"))
    assert source.unique_id == "A_battery"
    assert source_device.connections == {("bluetooth", "A")}


@pytest.mark.parametrize("replace_device", [False, True])
def test_transition_preserves_or_discards_only_owned_records(
    registries, replace_device
):
    entry = make_entry()
    entry.data.update(
        {
            "address": "B",
            CONF_REGISTRY_ID: "B",
            CONF_PREVIOUS_REGISTRY_ID: "A",
            CONF_REPLACE_DEVICE: replace_device,
        }
    )
    source = entity("A_battery")
    other = entity("other_battery", entry_id="other")
    registries.entities = {source.entity_id: source, other.entity_id: other}
    source_device = device("A")
    other_device = device("other", entry_id="other")
    registries.devices = {"A": source_device, "other": other_device}
    registry.async_apply_registry_transition(FakeHass(), entry)
    assert registries.entities[other.entity_id] is other
    assert registries.devices["other"] is other_device
    if replace_device:
        assert source.entity_id not in registries.entities
        assert "A" not in registries.devices
    else:
        assert source.unique_id == "B_battery"
        assert source_device.identifiers == {(DOMAIN, "B")}
        assert source_device.connections == {("bluetooth", "B")}


def test_replacement_detaches_only_current_owner_from_shared_device(registries):
    entry = make_entry()
    entry.data.update(
        {
            "address": "B",
            CONF_REGISTRY_ID: "B",
            CONF_PREVIOUS_REGISTRY_ID: "A",
            CONF_REPLACE_DEVICE: True,
        }
    )
    source = entity("A_battery")
    other = entity("other_battery", entry_id="other-entry", platform="other")
    shared = device("A")
    shared.config_entry_id = None
    shared.config_entries.add("other-entry")
    shared.identifiers.add(("other", "shared"))
    shared.connections.add(("mac", "preserve-me"))
    registries.entities = {source.entity_id: source, other.entity_id: other}
    registries.devices = {shared.id: shared}

    registry.async_apply_registry_transition(FakeHass(), entry)

    assert source.entity_id not in registries.entities
    assert registries.entities[other.entity_id] is other
    assert registries.devices[shared.id] is shared
    assert shared.config_entries == {"other-entry"}
    assert shared.identifiers == {(DOMAIN, "A"), ("other", "shared")}
    assert shared.connections == {
        ("bluetooth", "A"),
        ("mac", "preserve-me"),
    }
    assert registries.device_updates == [
        (shared.id, {"remove_config_entry_id": entry.entry_id})
    ]


@pytest.mark.parametrize(
    ("device_identifier", "device_address", "target_id", "target_address", "conflict"),
    [
        ("A", "A", "B", "B", True),
        ("A", "A", "A", "A", False),
        ("target", "B", "target", "B", False),
    ],
)
def test_shared_migration_only_rejects_identity_changes(
    registries, device_identifier, device_address, target_id, target_address, conflict
):
    entry = make_entry()
    entry.data.update(
        {
            "address": target_address,
            CONF_REGISTRY_ID: target_id,
            CONF_PREVIOUS_REGISTRY_ID: "A",
            CONF_REPLACE_DEVICE: False,
        }
    )
    shared = device(device_identifier, address=device_address)
    shared.config_entry_id = None
    shared.config_entries.add("other-entry")
    registries.devices[shared.id] = shared

    assert (
        registry.async_registry_transition_conflicts(
            FakeHass(), entry, target_id, target_address
        )
        is conflict
    )
    if conflict:
        with pytest.raises(HomeAssistantError, match="conflicts"):
            registry.async_apply_registry_transition(FakeHass(), entry)
        assert registries.device_updates == []
        assert shared.identifiers == {(DOMAIN, device_identifier)}
        assert shared.connections == {("bluetooth", device_address)}
    else:
        registry.async_apply_registry_transition(FakeHass(), entry)
        assert registries.device_updates == []
        assert shared.identifiers == {(DOMAIN, device_identifier)}
        assert shared.connections == {("bluetooth", device_address)}


def test_device_owner_check_prefers_modern_config_entry_id_and_has_lazy_fallback():
    class ModernDevice:
        config_entry_id = "entry-id"

        @property
        def config_entries(self):
            raise AssertionError("deprecated ownership property was evaluated")

    assert not registry._device_has_other_config_entries(ModernDevice(), "entry-id")
    assert registry._device_has_other_config_entries(ModernDevice(), "other-entry")
    legacy_device = SimpleNamespace(
        config_entry_id=None, config_entries={"entry-id", "other-entry"}
    )
    assert registry._device_has_other_config_entries(legacy_device, "entry-id")


def test_transition_rechecks_collisions_before_any_mutation(registries):
    entry = make_entry()
    entry.data.update(
        {
            "address": "B",
            CONF_REGISTRY_ID: "B",
            CONF_PREVIOUS_REGISTRY_ID: "A",
            CONF_REPLACE_DEVICE: False,
        }
    )
    source = entity("A_battery")
    conflicting = entity("B_battery", entry_id="other")
    registries.entities = {source.entity_id: source, conflicting.entity_id: conflicting}
    with pytest.raises(HomeAssistantError, match="conflicts"):
        registry.async_apply_registry_transition(FakeHass(), entry)
    assert source.unique_id == "A_battery"


def test_transition_keeps_stable_ids_and_unrelated_device_metadata(registries):
    entry = make_entry()
    entry.data.update(
        {
            "address": "B",
            CONF_REGISTRY_ID: "A",
            CONF_PREVIOUS_REGISTRY_ID: "A",
            CONF_REPLACE_DEVICE: False,
        }
    )
    stable = entity("A_battery")
    foreign = entity("foreign", platform="other")
    source_device = device("A")
    source_device.identifiers.add(("other", "extra"))
    source_device.connections.add(("mac", "other"))
    registries.entities = {stable.entity_id: stable, foreign.entity_id: foreign}
    registries.devices = {"A": source_device}
    registry.async_apply_registry_transition(FakeHass(), entry)
    assert stable.unique_id == "A_battery"
    assert foreign.unique_id == "foreign"
    assert source_device.identifiers == {(DOMAIN, "A"), ("other", "extra")}
    assert source_device.connections == {("bluetooth", "B"), ("mac", "other")}


@pytest.mark.parametrize(
    "connections",
    [None, set(), {("bluetooth", "A")}, {("bluetooth", "A"), ("bluetooth", "B")}],
)
def test_source_address_only_identifies_an_intact_unambiguous_device(
    registries, connections
):
    entry = make_entry()
    entry.data[CONF_PREVIOUS_REGISTRY_ID] = "source"
    if connections is not None:
        source = device("source")
        source.connections = connections | {("mac", "unrelated")}
        registries.devices[source.id] = source
    assert registry.async_registry_source_address(FakeHass(), entry) == (
        "A" if connections == {("bluetooth", "A")} else None
    )


@pytest.mark.parametrize("device_migrated", [False, True])
def test_partially_migrated_records_are_idempotently_retryable(
    registries, device_migrated
):
    entry = make_entry()
    entry.data.update(
        {
            "address": "B",
            CONF_REGISTRY_ID: "target",
            CONF_PREVIOUS_REGISTRY_ID: "source",
            CONF_REPLACE_DEVICE: False,
        }
    )
    original = entity("source_battery")
    migrated = entity("target_temperature")
    registries.entities = {original.entity_id: original, migrated.entity_id: migrated}
    record = device(
        "target" if device_migrated else "source",
        address="B" if device_migrated else "A",
    )
    registries.devices[record.id] = record
    assert not registry.async_registry_transition_conflicts(
        FakeHass(), entry, "target", "B"
    )
    registry.async_apply_registry_transition(FakeHass(), entry)
    registry.async_apply_registry_transition(FakeHass(), entry)
    assert original.unique_id == "target_battery"
    assert migrated.unique_id == "target_temperature"
    assert record.identifiers == {(DOMAIN, "target")}
    assert record.connections == {("bluetooth", "B")}


def test_partial_migration_rejects_duplicate_logical_entities(registries):
    entry = make_entry()
    entry.data.update({CONF_PREVIOUS_REGISTRY_ID: "source", CONF_REGISTRY_ID: "target"})
    source = entity("source_battery")
    duplicate = entity("target_battery")
    registries.entities = {source.entity_id: source, duplicate.entity_id: duplicate}
    assert registry.async_registry_transition_conflicts(
        FakeHass(), entry, "target", "B"
    )
