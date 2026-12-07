"""Shared fake clients and fixtures for real Home Assistant lifecycle tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from typing import Any
import re

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import CONF_ADDRESS
from homeassistant import config_entries
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.frame import ReportBehavior

from custom_components.allpowers_ble.const import (
    CONF_DEVICE_NAME,
    CONF_DEVICE_CHANGE,
    NOTIFY_UUID,
    DOMAIN,
    SERVICE_UUID,
    WRITE_UUID,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions

from tests.helpers import snapshot
from tests.ha_stubs import FakeCharacteristic


class StatefulFakeClient:
    """Integration-facing fake BLE transport used for real HA lifecycle tests."""

    instances: list[StatefulFakeClient] = []
    default_state = snapshot()

    def __init__(
        self,
        *,
        hass: Any,
        address: str,
        advertised_name: str,
        device_identity: str,
        options: ConnectionOptions,
        identity_conflicted: bool = False,
        model_identity_callback: Callable[[str], None] | None = None,
        identity_conflict_callback: Callable[[bool], None] | None = None,
        config_entry_id: str | None = None,
    ) -> None:
        del hass, config_entry_id
        self.address = address.upper()
        self.options = options
        self.identity_conflicted = identity_conflicted
        self.model_identity_callback = model_identity_callback
        self.identity_conflict_callback = identity_conflict_callback
        self.callback: Callable[[], None] | None = None
        self.advertisements: list[Any] = []
        self.calls: list[tuple[str, Any]] = []
        self.errors: dict[str, Exception] = {}
        self.started = False
        self.stopped = False
        self.runtime_failure_reason: str | None = None
        self.functional_recovery_count = 0
        self._snapshot = replace(
            StatefulFakeClient.default_state,
            advertised_name=advertised_name,
            model_identity=device_identity,
        )
        StatefulFakeClient.instances.append(self)

    def set_update_callback(self, callback: Callable[[], None] | None) -> None:
        self.callback = callback

    def snapshot(self):
        return self._snapshot

    def set_snapshot(self, value) -> None:
        self._snapshot = value
        if self.callback is not None:
            self.callback()

    def update_advertisement(self, service_info: Any) -> None:
        self.advertisements.append(service_info)
        advertised_name = service_info.name or self._snapshot.advertised_name
        model_identity = self._snapshot.model_identity
        if service_info.name and "R600" in service_info.name.upper():
            if service_info.name != model_identity:
                model_identity = service_info.name
            if (
                model_identity == service_info.name
                and service_info.name != self._snapshot.model_identity
                and self.model_identity_callback is not None
            ):
                self.model_identity_callback(model_identity)
        self._snapshot = replace(
            self._snapshot,
            advertised_name=advertised_name,
            model_identity=model_identity,
            rssi=getattr(service_info, "rssi", self._snapshot.rssi),
        )
        if self.callback is not None:
            self.callback()

    async def async_start(self) -> None:
        self.calls.append(("start", None))
        self.started = True

    async def async_stop(self) -> None:
        self.calls.append(("stop", None))
        self.stopped = True

    async def async_wait_ready(self, timeout: float) -> None:
        self.calls.append(("wait_ready", timeout))

    async def async_apply_options(self, options: ConnectionOptions) -> None:
        self.calls.append(("apply_options", options))
        self.options = options

    async def async_set_ac(self, enabled: bool) -> None:
        self.calls.append(("set_ac", enabled))
        if error := self.errors.get("set_ac"):
            raise error

    async def async_set_dc(self, enabled: bool) -> None:
        self.calls.append(("set_dc", enabled))

    async def async_set_light(self, enabled: bool) -> None:
        self.calls.append(("set_light", enabled))

    async def async_set_eco(self, enabled: bool) -> None:
        self.calls.append(("set_eco", enabled))

    async def async_set_car_charger(self, enabled: bool) -> None:
        self.calls.append(("set_car_charger", enabled))


class LifecycleFakeGattClient:
    """GATT transport fake for production-client setup and rollback tests."""

    def __init__(
        self,
        status_frame: bytes,
        *,
        fail_status_writes: int = 0,
        disconnect_failures: int = 0,
    ) -> None:
        self.is_connected = True
        self.status_frame = status_frame
        self.fail_status_writes = fail_status_writes
        self.disconnect_failures = disconnect_failures
        self.writes = 0
        self.disconnect_calls = 0
        self.notification_callback: Callable[..., None] | None = None
        notify = FakeCharacteristic(("notify",))
        write = FakeCharacteristic(("write-without-response",))
        self.services = SimpleNamespace(
            get_service=lambda uuid: (
                SimpleNamespace(
                    get_characteristic=lambda characteristic_uuid: {
                        NOTIFY_UUID: notify,
                        WRITE_UUID: write,
                    }.get(characteristic_uuid)
                )
                if uuid == SERVICE_UUID
                else None
            )
        )

    async def start_notify(self, characteristic: Any, callback: Any) -> None:
        del characteristic
        self.notification_callback = callback

    async def write_gatt_char(
        self,
        characteristic: Any,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        del characteristic, data, response
        self.writes += 1
        if self.fail_status_writes:
            self.fail_status_writes -= 1
            raise RuntimeError("injected status request write failure")
        assert self.notification_callback is not None
        self.notification_callback(
            FakeCharacteristic(("notify",)),
            bytearray(self.status_frame),
        )

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        if self.disconnect_failures:
            self.disconnect_failures -= 1
            raise RuntimeError("injected GATT disconnect failure")
        self.is_connected = False


@pytest.fixture(autouse=True)
def reset_stateful_client() -> None:
    StatefulFakeClient.instances.clear()
    StatefulFakeClient.default_state = snapshot()


@pytest.fixture(autouse=True)
def strict_reload_listener_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enforce Core's announced reload/listener error before 2026.12 is released."""
    monkeypatch.setattr(
        config_entries,
        "report_usage",
        partial(
            config_entries.report_usage,
            custom_integration_behavior=ReportBehavior.ERROR,
        ),
    )


@pytest.fixture(name="bluetooth_callbacks")
def bluetooth_callbacks(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, Any]]:
    """Patch Bluetooth APIs used by setup_entry and capture passive callbacks."""

    from homeassistant.components import bluetooth

    callbacks: list[tuple[Any, Any]] = []

    monkeypatch.setattr(
        bluetooth,
        "async_ble_device_from_address",
        lambda hass, address, connectable: object(),
    )

    def register_callback(hass: Any, callback: Any, matcher: Any, mode: Any):
        del hass, mode
        callbacks.append((callback, matcher))

        def unsubscribe() -> None:
            callbacks.remove((callback, matcher))

        return unsubscribe

    monkeypatch.setattr(bluetooth, "async_register_callback", register_callback)
    return callbacks


def _make_entry(address: str, *, title: str) -> MockConfigEntry:
    device_name = re.sub(r"\s+[0-9A-Fa-f]{4}$", "", title)
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=address,
        version=1,
        minor_version=1,
        title=title,
        data={CONF_ADDRESS: address, "device_name": device_name},
        options=ConnectionOptions().as_dict(),
    )


def _keys_for_address(hass, address: str) -> set[str]:
    registry = er.async_get(hass)
    prefix = f"{address}_"
    return {
        entry.unique_id[len(prefix) :]
        for entry in registry.entities.values()
        if entry.unique_id.startswith(prefix)
    }


def _count_unique_id(hass, unique_id: str, *, domain: str) -> int:
    registry = er.async_get(hass)
    prefix = f"{domain}."
    return sum(
        1
        for entry in registry.entities.values()
        if entry.unique_id == unique_id and entry.entity_id.startswith(prefix)
    )


async def _setup_cross_entry_device(
    hass,
    monkeypatch: pytest.MonkeyPatch,
    *,
    other_address: str | None = None,
) -> dict[str, Any]:
    """Create separate entry-owned devices with the same Bluetooth connection."""
    import custom_components.allpowers_ble.client as client_module
    from homeassistant.helpers import area_registry as ar

    address_a = "AA:BB:CC:DD:EE:FF"
    address_b = "11:22:33:44:55:66"
    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry(address_a, title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    other_entry = MockConfigEntry(
        domain="other_integration", unique_id="shared-owner", title="Other owner"
    )
    other_entry.add_to_hass(hass)

    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    original_device = dr.async_entries_for_config_entry(devices, entry.entry_id)[0]
    other_device = devices.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={(other_entry.domain, "shared-device")},
        connections={(dr.CONNECTION_BLUETOOTH, other_address or address_a)},
    )
    assert other_device.id != original_device.id
    owner_device = devices.async_get(other_device.id)
    assert owner_device is not None
    other_entity = entities.async_get_or_create(
        "sensor",
        other_entry.domain,
        "shared_battery",
        config_entry=other_entry,
        device_id=owner_device.id,
    )
    area = ar.async_get(hass).async_create("Shared station")
    devices.async_update_device(
        owner_device.id, name_by_user="Shared battery", area_id=area.id
    )
    owner_device = devices.async_get(owner_device.id)
    assert owner_device is not None
    original_entity_ids = {
        record.entity_id
        for record in er.async_entries_for_config_entry(entities, entry.entry_id)
    }
    original_identifiers = set(owner_device.identifiers)
    original_connections = set(owner_device.connections)
    return {
        "address_a": address_a,
        "address_b": address_b,
        "entry": entry,
        "other_entry": other_entry,
        "entities": entities,
        "devices": devices,
        "original_device": original_device,
        "other_device_id": owner_device.id,
        "other_entity": other_entity,
        "area": area,
        "original_entity_ids": original_entity_ids,
        "original_identifiers": original_identifiers,
        "original_connections": original_connections,
    }


@pytest.fixture(name="reconfigure_address")
def reconfigure_address(hass, monkeypatch: pytest.MonkeyPatch, bluetooth_callbacks):
    import custom_components.allpowers_ble.config_flow as flow_module

    async def request_scan(_hass) -> None:
        pass

    async def probe(_hass, **kwargs) -> None:
        del kwargs

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)

    async def reconfigure(entry, address, choice):
        monkeypatch.setattr(
            flow_module.bluetooth,
            "async_discovered_service_info",
            lambda hass, connectable: [
                SimpleNamespace(
                    address=address, name="ALLPOWERS R600", service_uuids=[SERVICE_UUID]
                )
            ],
        )
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_ADDRESS: address,
                CONF_DEVICE_NAME: "ALLPOWERS R600",
                CONF_DEVICE_CHANGE: choice,
            },
        )
        await hass.async_block_till_done()
        return result

    return reconfigure
