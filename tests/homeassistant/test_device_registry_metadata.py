"""Real Home Assistant device-registry checks for metadata refresh."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.config import device_registry as registry_websocket
from homeassistant.core import HomeAssistant
from homeassistant.config_entries import ConfigEntryState

from homeassistant.const import CONF_ADDRESS
from homeassistant.helpers import device_registry as dr

from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.const import DOMAIN
from custom_components.allpowers_ble.coordinator import AllpowersCoordinator
from custom_components.allpowers_ble.entity import AllpowersEntity
from custom_components.allpowers_ble.hil.capabilities import async_register
from custom_components.allpowers_ble.protocol.codec import decode_notification
from custom_components.allpowers_ble.protocol.models import SettingsData

from scripts.hil.api import HAClient
from scripts.hil.discovery import find_devices
from scripts.hil.environment import build_session
from scripts.hil.guided import build_tier_plan, capability_identity_matches_session

from tests.helpers import FakeIntegrationClient, snapshot
from tests._support.capabilities import capability_summary

pytestmark = pytest.mark.homeassistant


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_settings", [False, True])
async def test_decoded_revisions_bind_registry_and_live_hil_identity(
    hass: HomeAssistant,
    hass_ws_client: Any,
    notification_builder: Callable[[int, bytes], bytes],
    monkeypatch: pytest.MonkeyPatch,
    initial_settings: bool,
) -> None:
    """Real HA registry and WS results agree with standalone guided identity."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        state=ConfigEntryState.LOADED,
        unique_id="AA:BB:CC:DD:EE:FF",
        version=1,
        minor_version=1,
        title="ALLPOWERS R600 AABB",
        data={CONF_ADDRESS: "AA:BB:CC:DD:EE:FF", "device_name": "ALLPOWERS R600"},
        options={},
    )
    entry.add_to_hass(hass)

    def decoded(firmware: int) -> SettingsData:
        packet = decode_notification(
            notification_builder(0x03, bytes((0xB5, 4, 0, 0, 0x03, firmware)))
        )
        assert isinstance(packet, SettingsData)
        return packet

    bcd = decoded(0x34)
    hexadecimal = decoded(0xF1)
    first_settings = hexadecimal if initial_settings else None
    client = FakeIntegrationClient(state=replace(snapshot(), settings=first_settings))
    # This coordinator test fake provides the client contract exercised here;
    # the runtime object remains the real Home Assistant config entry.
    coordinator = AllpowersCoordinator(hass, entry, cast(AllpowersBLEClient, client))
    runtime_client = SimpleNamespace(
        options=client.options,
        active_session_generation=1,
        has_pending_transaction=False,
        write_authority_revoked=False,
        snapshot=lambda: coordinator.data,
    )
    runtime_client.diagnostic_summary = lambda: capability_summary(
        generation=(
            runtime_client.active_session_generation
            if coordinator.data.connected
            else None
        ),
        logical_connected=coordinator.data.connected,
        transport_connected=coordinator.data.connected,
        status_fresh=coordinator.status_is_fresh,
        settings_fresh=coordinator.settings_are_fresh,
        route="local_adapter" if coordinator.data.connected else None,
        status_notifications=1 if coordinator.data.connected else None,
    )
    entry.runtime_data = SimpleNamespace(coordinator=coordinator, client=runtime_client)

    registry = dr.async_get(hass)
    entity = AllpowersEntity(entry, "battery")
    device = registry.async_get_or_create_from_info(
        config_entry_id=entry.entry_id,
        device_info=entity.device_info,
    )
    assert device.hw_version == ("0.3" if initial_settings else None)
    assert device.sw_version == ("0xF1" if initial_settings else None)

    await async_register(hass)
    registry_websocket.async_setup(hass)
    ws = await hass_ws_client()
    api = HAClient("http://127.0.0.1:8123", "test-token")

    async def observed() -> tuple[dict[str, Any], list[Any]]:
        await ws.send_json_auto_id({"type": "config/device_registry/list"})
        devices = await ws.receive_json()
        assert devices["success"] is True
        await ws.send_json_auto_id(
            {"type": DOMAIN + "/hil/capabilities", "entry_id": entry.entry_id}
        )
        capabilities = await ws.receive_json()
        assert capabilities["success"] is True
        monkeypatch.setattr(
            api, "websocket", lambda _commands: [capabilities["result"]]
        )
        return dict(api.hil_capabilities(entry.entry_id)), devices["result"]

    for packet, raw, expected in ((bcd, 0x34, "3.4"), (hexadecimal, 0xF1, "0xF1")):
        client.set_snapshot(snapshot(settings_data=packet))
        updated = registry.async_get(device.id)
        assert isinstance(updated, dr.DeviceEntry)
        assert (updated.hw_version, updated.sw_version) == ("0.3", expected)
        capabilities, devices = await observed()
        assert capabilities["raw_hardware_revision"] == 0x03
        assert capabilities["hardware_revision"] == "0.3"
        assert capabilities["raw_firmware_revision"] == raw
        assert capabilities["firmware_revision"] == expected
        (selected,) = find_devices([], devices, None)
        assert (selected.hardware, selected.firmware) == ("0.3", expected)
        session = build_session(
            run_id="0123456789abcdef",
            requested_route="local_adapter",
            device=selected,
            environment={"integration": {}},
            sample={},
        )
        session["test_plan"] = build_tier_plan(
            "bronze", capabilities, {}, observed_route=None
        )
        assert capability_identity_matches_session(
            capabilities, session, selected_device=selected
        )

    for state in (
        snapshot(settings_data=decoded(0)),
        snapshot(settings_data=replace(bcd, firmware_version="AA:BB:CC:DD:EE:FF")),
        snapshot(settings_data=bcd, settings_age=100_000),
        snapshot(settings_data=bcd, connected=False),
        replace(snapshot(settings_data=bcd), settings_monotonic=None),
    ):
        client.set_snapshot(state)
        capabilities, _ = await observed()
        assert capabilities["firmware_revision"] is None
        assert capabilities["raw_firmware_revision"] is None
        assert not capability_identity_matches_session(capabilities, session)
        updated = registry.async_get_or_create_from_info(
            config_entry_id=entry.entry_id, device_info=entity.device_info
        )
        assert updated.sw_version == "0xF1"

    runtime_client.active_session_generation = 2
    capabilities, _ = await observed()
    assert capabilities["session_generation"] == 2
    assert capabilities["hardware_revision"] is None
    assert capabilities["raw_hardware_revision"] is None
    assert capabilities["firmware_revision"] is None
    assert not capability_identity_matches_session(capabilities, session)

    client.set_snapshot(snapshot(settings_data=hexadecimal))
    capabilities, _ = await observed()
    assert capability_identity_matches_session(capabilities, session)

    await coordinator.async_shutdown()
