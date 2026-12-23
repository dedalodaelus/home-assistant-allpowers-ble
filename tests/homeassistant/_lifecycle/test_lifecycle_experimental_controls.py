"""Real HA options and switch lifecycle tests for experimental output consent."""

from __future__ import annotations

from dataclasses import replace
from types import MappingProxyType
from typing import Any, cast

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.allpowers_ble.const import DOMAIN
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client.model_profiles import (
    ExperimentalControlPolicy,
    ModelFeature,
    ModelFeatureCapability,
    PhysicalPresence,
    R1500_EVIDENCE_SUPPORT,
)
from custom_components.allpowers_ble.device_client.models import AllpowersSnapshot
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StateUnavailableError
from custom_components.allpowers_ble._config_flow.options import (
    SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS,
)
from tests.homeassistant._lifecycle.support import (
    StatefulFakeClient,
    _keys_for_address,
    _make_entry,
)
from tests.ha_stubs import FakeCharacteristic
from tests.helpers import settings, snapshot, status
from tests._support.r1500_station import R1500Station

pytestmark = pytest.mark.homeassistant

SCOPE = "ap-r1500-lite/hw-0.1/fw-0.6/v1"
AC_SWITCH = "switch.ap_r1500_lite_eeff_ac_output"
DC_SWITCH = "switch.ap_r1500_lite_eeff_dc_output"


def _payload(*, ac: bool, dc: bool, acknowledge: bool) -> dict[str, dict[str, Any]]:
    return {
        SECTION_CONNECTION_HEALTH: {
            "status_interval": 20,
            "stale_timeout": 31,
            "watchdog_timeout": 45,
        },
        SECTION_ADVANCED_TIMING: {
            "reconnect_max_delay": 60,
            "settings_stale_timeout": 600,
            "settings_keepalive": False,
            "settings_keepalive_interval": 540,
        },
        SECTION_EXPERIMENTAL_CONTROLS: {
            "enable_car_charger": False,
            "enable_experimental_ac_output": ac,
            "enable_experimental_dc_output": dc,
            "acknowledge_experimental_risk": acknowledge,
        },
    }


@pytest.mark.asyncio
async def test_real_options_flow_persists_independent_scope_and_adds_switch_live(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    state = replace(
        snapshot(
            settings_data=settings(
                hardware_version="0.1",
                raw_hardware_version=0x01,
                firmware_version="0.6",
                raw_firmware_version=0x06,
            )
        ),
        model_identity="AP R1500 LITE",
        advertised_name="AP R1500 LITE",
        session_hardware_version="0.1",
        session_raw_hardware_version=0x01,
    )
    monkeypatch.setattr(StatefulFakeClient, "default_state", state)
    monkeypatch.setattr(StatefulFakeClient, "instances", [])
    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry(
        "AA:BB:CC:DD:EE:FF",
        title="AP R1500 LITE EEFF",
        device_identity="AP R1500 LITE",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = StatefulFakeClient.instances[0]
    assert _keys_for_address(hass, "AA:BB:CC:DD:EE:FF") >= {
        "ac_output",
        "dc_output",
    }

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=False)
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "experimental_risk_not_acknowledged"}
    assert entry.options["experimental_ac_output_scope"] is None

    wrong_firmware_state = replace(
        state,
        settings=settings(
            hardware_version="0.1",
            raw_hardware_version=0x01,
            firmware_version="0.5",
            raw_firmware_version=0x05,
        ),
        session_hardware_version="0.1",
        session_raw_hardware_version=0x01,
    )
    client.set_snapshot(wrong_firmware_state)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=True)
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "experimental_control_not_eligible"}

    client.set_snapshot(state)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=True)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert str(entry.options.get("experimental_ac_output_scope")) == SCOPE
    switch_ids = hass.states.async_entity_ids("switch")
    assert "switch.ap_r1500_lite_eeff_ac_output" in switch_ids
    assert "switch.ap_r1500_lite_eeff_dc_output" not in switch_ids
    assert StatefulFakeClient.instances == [client]
    assert not client.stopped
    assert sum(name == "apply_options" for name, _ in client.calls) == 1

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    reloaded_client = StatefulFakeClient.instances[-1]
    assert reloaded_client is not client
    assert not any(name in {"set_ac", "set_dc"} for name, _ in reloaded_client.calls)
    assert str(entry.options.get("experimental_ac_output_scope")) == SCOPE
    assert "switch.ap_r1500_lite_eeff_ac_output" in hass.states.async_entity_ids(
        "switch"
    )
    assert "switch.ap_r1500_lite_eeff_dc_output" not in hass.states.async_entity_ids(
        "switch"
    )

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_live_opt_out_blocks_real_client_service_and_reconnect(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """The HA options path revokes writes at the real-client GATT boundary."""
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    real_client_type = client_module.AllpowersBLEClient
    clients: list[AllpowersBLEClient] = []
    stations: list[R1500Station] = []

    def create_client(**kwargs: Any) -> AllpowersBLEClient:
        client = real_client_type(**kwargs)
        station = R1500Station()

        async def start() -> None:
            client._activate_session_generation()
            client._client = cast(BleakClient, station)
            client._write_characteristic = cast(
                BleakGATTCharacteristic, FakeCharacteristic()
            )
            client._connected = True
            client._disconnect_event.clear()
            now = client._loop_time()
            client._status = status(
                dc_enabled=False,
                ac_enabled=False,
                light_enabled=True,
                raw_flags=0x10,
            )
            client._status_monotonic = now
            client._settings = settings(
                hardware_version="0.1",
                raw_hardware_version=0x01,
                firmware_version="0.6",
                raw_firmware_version=0x06,
            )
            client._settings_monotonic = now
            client._session_hardware_revision = ("0.1", 0x01)
            client._ready_event.set()
            client._emit_update()

        monkeypatch.setattr(client, "async_start", start)
        monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
        clients.append(client)
        stations.append(station)
        return client

    monkeypatch.setattr(client_module, "AllpowersBLEClient", create_client)
    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(
        address,
        title="AP R1500 LITE EEFF",
        device_identity="AP R1500 LITE",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = clients[0]
    station = stations[0]
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output")
    assert entity_id is None

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=True)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["experimental_ac_output_scope"] == SCOPE
    entity_id = registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output")
    assert entity_id is not None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert station.writes == [bytes.fromhex("a5 65 00 b1 01 01 00 22 53")]
    assert station.outputs == 0x22

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=False, dc=False, acknowledge=False)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["experimental_ac_output_scope"] is None
    revoked_state = hass.states.get(entity_id)
    assert revoked_state is not None and revoked_state.state == "unavailable"
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(False)
    assert station.writes == [bytes.fromhex("a5 65 00 b1 01 01 00 22 53")]
    assert station.outputs == 0x22

    # A fresh same-revision GATT session cannot restore revoked consent.
    from custom_components.allpowers_ble.device_client.session import (
        _invalidate_runtime_session,
    )

    _invalidate_runtime_session(client)
    client._activate_session_generation()
    client._client = cast(BleakClient, station)
    client._write_characteristic = cast(BleakGATTCharacteristic, FakeCharacteristic())
    client._connected = True
    client._disconnect_event.clear()
    now = client._loop_time()
    client._status = status(
        dc_enabled=False,
        ac_enabled=True,
        light_enabled=True,
        raw_flags=0x12,
    )
    client._status_monotonic = now
    client._settings = settings(
        hardware_version="0.1",
        raw_hardware_version=0x01,
        firmware_version="0.6",
        raw_firmware_version=0x06,
    )
    client._settings_monotonic = now
    client._session_hardware_revision = ("0.1", 0x01)
    client._ready_event.set()
    client._emit_update()
    await hass.async_block_till_done()
    reconnect_state = hass.states.get(entity_id)
    assert reconnect_state is not None and reconnect_state.state == "unavailable"
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(False)
    assert station.writes == [bytes.fromhex("a5 65 00 b1 01 01 00 22 53")]

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _r1500_state(*, settings_age: float = 0.0) -> AllpowersSnapshot:
    """Return the reviewed revision with independently aged settings."""
    return replace(
        snapshot(
            settings_data=settings(
                hardware_version="0.1",
                raw_hardware_version=0x01,
                firmware_version="0.6",
                raw_firmware_version=0x06,
            ),
            settings_age=settings_age,
        ),
        model_identity="AP R1500 LITE",
        advertised_name="AP R1500 LITE",
        session_hardware_version="0.1",
        session_raw_hardware_version=0x01,
    )


async def _setup_r1500(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    options: ConnectionOptions,
) -> Any:
    """Set up one R1500 entry whose consent was persisted before startup."""
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(StatefulFakeClient, "default_state", _r1500_state())
    monkeypatch.setattr(StatefulFakeClient, "instances", [])
    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry(
        "AA:BB:CC:DD:EE:FF",
        title="AP R1500 LITE EEFF",
        device_identity="AP R1500 LITE",
    )
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options=options.as_dict())
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _reload(hass: HomeAssistant, entry: Any) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _is_usable(hass: HomeAssistant, entity_id: str) -> bool:
    state = hass.states.get(entity_id)
    return state is not None and state.state != "unavailable"


@pytest.mark.asyncio
async def test_old_scope_consent_stays_blocked_until_risk_is_acknowledged_again(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Consent for a superseded scope neither exposes nor silently renews access."""
    del enable_custom_integrations, bluetooth_callbacks
    old_scope = "ap-r1500-lite/hw-0.1/fw-0.6/v0"
    entry = await _setup_r1500(
        hass, monkeypatch, ConnectionOptions(experimental_ac_output_scope=old_scope)
    )
    assert hass.states.get(AC_SWITCH) is None
    assert hass.states.get(DC_SWITCH) is None

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=False)
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "experimental_risk_not_acknowledged"}
    assert entry.options["experimental_ac_output_scope"] == old_scope
    assert hass.states.get(AC_SWITCH) is None

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=False, acknowledge=True)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["experimental_ac_output_scope"] == SCOPE
    assert _is_usable(hass, AC_SWITCH)
    assert hass.states.get(DC_SWITCH) is None

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_withdrawn_policy_revokes_stored_consent_live_and_after_reload(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Persisted consent cannot outlive the reviewed policy that allowed it."""
    del enable_custom_integrations, bluetooth_callbacks
    from custom_components.allpowers_ble.device_client import model_support

    entry = await _setup_r1500(
        hass, monkeypatch, ConnectionOptions(experimental_ac_output_scope=SCOPE)
    )
    assert _is_usable(hass, AC_SWITCH)

    monkeypatch.setattr(
        model_support, "EXPERIMENTAL_CONTROL_POLICIES", MappingProxyType({})
    )
    StatefulFakeClient.instances[-1].set_snapshot(_r1500_state())
    await hass.async_block_till_done()
    assert not _is_usable(hass, AC_SWITCH)

    await _reload(hass, entry)
    assert entry.options["experimental_ac_output_scope"] == SCOPE
    assert not _is_usable(hass, AC_SWITCH)
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": AC_SWITCH}, blocking=True
    )
    assert not any(
        name == "set_ac"
        for client in StatefulFakeClient.instances
        for name, _ in client.calls
    )

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_dc_only_opt_in_persists_and_exposes_only_dc_after_reload(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """DC consent is independent of AC through submission, service and reload."""
    del enable_custom_integrations, bluetooth_callbacks
    entry = await _setup_r1500(hass, monkeypatch, ConnectionOptions())
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=False, dc=True, acknowledge=True)
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    for reload_first in (False, True):
        if reload_first:
            await _reload(hass, entry)
        assert entry.options["experimental_ac_output_scope"] is None
        assert entry.options["experimental_dc_output_scope"] == SCOPE
        assert hass.states.get(AC_SWITCH) is None
        assert _is_usable(hass, DC_SWITCH)
        client = StatefulFakeClient.instances[-1]
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": DC_SWITCH}, blocking=True
        )
        assert [call for call in client.calls if call[0].startswith("set_")] == [
            ("set_dc", False)
        ]

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_stale_settings_disable_the_switch_and_refuse_new_consent(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Cached revision facts establish neither availability nor eligibility."""
    del enable_custom_integrations, bluetooth_callbacks
    entry = await _setup_r1500(
        hass, monkeypatch, ConnectionOptions(experimental_ac_output_scope=SCOPE)
    )
    client = StatefulFakeClient.instances[-1]
    assert _is_usable(hass, AC_SWITCH)

    # The dialog opens while DC is eligible, then its settings evidence expires.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    client.set_snapshot(_r1500_state(settings_age=700))
    await hass.async_block_till_done()
    assert entry.runtime_data.coordinator.status_is_fresh
    assert not _is_usable(hass, AC_SWITCH)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _payload(ac=True, dc=True, acknowledge=True)
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "experimental_control_not_eligible"}
    assert entry.options["experimental_dc_output_scope"] is None
    assert hass.states.get(DC_SWITCH) is None

    client.set_snapshot(_r1500_state())
    await hass.async_block_till_done()
    assert _is_usable(hass, AC_SWITCH)

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_controlled_profile_shares_options_persistence_and_entity_gating(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """A test-only DC profile uses the R1500 options and entity mechanism."""
    del enable_custom_integrations, bluetooth_callbacks
    from custom_components.allpowers_ble import entity as entity_module
    from custom_components.allpowers_ble._config_flow import options as flow_options
    from custom_components.allpowers_ble.device_client import model_support

    profile = "controlled-test-profile"
    scope = "controlled-test-profile/v1"
    support = replace(
        R1500_EVIDENCE_SUPPORT, model="Controlled test station", profile=profile
    )

    def capability(_support: object, feature: ModelFeature) -> ModelFeatureCapability:
        return ModelFeatureCapability(
            feature=feature,
            physical_presence=PhysicalPresence.PRESENT,
            evidence="Controlled lifecycle test profile only",
        )

    policy = ExperimentalControlPolicy(
        scope=scope,
        hardware=("0.1", 0x01),
        firmware=("0.6", 0x06),
        features=frozenset({ModelFeature.DC_OUTPUT}),
    )
    monkeypatch.setattr(
        model_support,
        "EXPERIMENTAL_CONTROL_POLICIES",
        MappingProxyType({profile: policy}),
    )
    for module in (model_support, entity_module):
        monkeypatch.setattr(module, "model_feature_capability", capability)
    for consumer in (entity_module, flow_options):
        monkeypatch.setattr(consumer, "runtime_model_support", lambda _: support)

    # R1500 consent does not carry over to another profile.
    entry = await _setup_r1500(
        hass, monkeypatch, ConnectionOptions(experimental_dc_output_scope=SCOPE)
    )
    assert hass.states.get(DC_SWITCH) is None

    payload = _payload(ac=False, dc=True, acknowledge=True)
    del payload[SECTION_EXPERIMENTAL_CONTROLS]["enable_experimental_ac_output"]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], payload
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["experimental_ac_output_scope"] is None
    assert entry.options["experimental_dc_output_scope"] == scope
    assert hass.states.get(AC_SWITCH) is None
    assert _is_usable(hass, DC_SWITCH)

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
