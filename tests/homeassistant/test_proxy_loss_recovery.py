"""Proxy-loss teardown and reload behavior with real Home Assistant libraries."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest
from custom_components.allpowers_ble import client as client_module
from aioesphomeapi import APIClient
from bleak import BleakClient
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak_esphome.backend.client import ESPHomeClient
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble.device_client import connection
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests._client_runtime.client_runtime_probe_support import ProbeClient
from tests._client_runtime.support import AutoStatusClient, make_client
from tests.helpers import ADDRESS
from tests.homeassistant._lifecycle.support import _make_entry

pytestmark = pytest.mark.homeassistant


def _offline_esphome_client() -> ESPHomeClient:
    """Build the real ESPHome backend around an API client never connected."""
    api = APIClient("127.0.0.1", 6053, None)
    device = BLEDevice(
        ADDRESS,
        "fake proxy route",
        {"source": "fake", "address_type": 0},
    )
    data = SimpleNamespace(
        client=api,
        bluetooth_device=SimpleNamespace(
            cache={}, async_untrack_client=lambda *_args: None
        ),
        device_info=SimpleNamespace(
            bluetooth_proxy_feature_flags_compat=lambda _version: 0
        ),
        api_version=None,
        title="synthetic proxy",
        scanner=None,
        disconnect_callbacks=set(),
    )
    return ESPHomeClient(device, client_data=cast(Any, data))


@pytest.mark.asyncio
async def test_real_esphome_teardown_freezes_initial_link_evidence() -> None:
    owner = make_client(ConnectionOptions())
    uncertain = _offline_esphome_client()
    uncertain._is_connected = True
    owner._client = cast(BleakClient, uncertain)

    for _ in range(2):
        _, error = await connection._disconnect_transport(
            owner, cast(BleakClient, uncertain), 1
        )
        assert isinstance(error, BleakError)
        assert not uncertain.is_connected
    assert owner._transport_release_states[id(uncertain)].connected_before_first_attempt

    proven = _offline_esphome_client()
    owner._client = cast(BleakClient, proven)
    _, error = await connection._disconnect_transport(
        owner, cast(BleakClient, proven), 1
    )
    assert error is None
    assert not proven.is_connected
    assert (
        owner._transport_release_states[id(proven)].connected_before_first_attempt
        is False
    )


@pytest.mark.parametrize("release_was_uncertain", [False, True])
@pytest.mark.asyncio
async def test_reload_keeps_uncertain_transport_in_failed_unload(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    release_was_uncertain: bool,
) -> None:
    del enable_custom_integrations
    runtime_fake = AutoStatusClient(status_frame)
    native = _offline_esphome_client()

    async def establish(*args: object, **kwargs: object) -> AutoStatusClient:
        del args, kwargs
        return runtime_fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda _hass, address, **_kwargs: BLEDevice(address, "ALLPOWERS R600", {}),
    )
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_register_callback",
        lambda *_args, **_kwargs: lambda: None,
    )
    entry = _make_entry(ADDRESS, title="ALLPOWERS R600")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if not release_was_uncertain:
        runtime_fake.is_connected = False

    async def fail_release() -> None:
        runtime_fake.is_connected = False
        native._is_connected = release_was_uncertain
        await native.disconnect()

    cast(Any, runtime_fake).disconnect = fail_release
    try:
        result = await hass.config_entries.async_unload(entry.entry_id)
        if release_was_uncertain:
            assert not result
            assert entry.state is ConfigEntryState.FAILED_UNLOAD
            assert entry.runtime_data.client._client is runtime_fake
        else:
            assert result
    finally:
        if entry.state is ConfigEntryState.FAILED_UNLOAD:
            # The real backend has no live proxy; restore its synthetic link flag
            # only so Core can finish test cleanup through a successful release.
            native._is_connected = False
            cast(Any, runtime_fake).disconnect = AutoStatusClient.disconnect.__get__(
                runtime_fake, AutoStatusClient
            )
            await entry.runtime_data.coordinator.async_shutdown()
            await hass.config_entries.async_remove(entry.entry_id)
            await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_home_assistant_stop_during_release_retry_waits_for_cleanup(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    del enable_custom_integrations
    runtime_fake = AutoStatusClient(status_frame)

    async def establish(*args: object, **kwargs: object) -> AutoStatusClient:
        del args, kwargs
        return runtime_fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda _hass, address, **_kwargs: BLEDevice(address, "ALLPOWERS R600", {}),
    )
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_register_callback",
        lambda *_args, **_kwargs: lambda: None,
    )
    entry = _make_entry(ADDRESS, title="ALLPOWERS R600")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    client = entry.runtime_data.client
    retry_entered = asyncio.Event()
    finish_release = asyncio.Event()
    calls = 0

    async def disconnect() -> None:
        nonlocal calls
        calls += 1
        runtime_fake.is_connected = False
        if calls == 1:
            raise BleakError("proxy release is uncertain")
        if calls == 2:
            retry_entered.set()
            await finish_release.wait()

    runtime_fake.disconnect = disconnect  # type: ignore[method-assign]
    try:
        client._request_disconnect(client._advertisement_generation)
        await asyncio.wait_for(retry_entered.wait(), timeout=2)
        assert client.diagnostic_summary().recovery.transport_release_pending

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await asyncio.wait_for(client._stop_event.wait(), timeout=1)
        finish_release.set()
        await hass.async_block_till_done()

        assert calls == 2
        assert client._connection_task is None
        assert client._client is None
        assert not client.diagnostic_summary().recovery.transport_release_pending
    finally:
        finish_release.set()
        if not client._stop_event.is_set():
            await entry.runtime_data.coordinator.async_shutdown()
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("link_lost_before_first_release", [False, True])
@pytest.mark.asyncio
async def test_real_esphome_probe_release_evidence_controls_reuse(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    link_lost_before_first_release: bool,
) -> None:
    """Use the real offline ESPHome disconnect behavior at the probe boundary."""
    del enable_custom_integrations

    class OfflineReleaseProbe(ProbeClient):
        def __init__(self) -> None:
            super().__init__([status_frame])
            self.offline = _offline_esphome_client()
            self.remote_owned = True

        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            await super().write_gatt_char(characteristic, data, response=response)
            if link_lost_before_first_release:
                self.is_connected = False
                self.remote_owned = False

        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            self.offline._is_connected = True
            try:
                await self.offline.disconnect()
            except BleakError:
                self.is_connected = self.offline.is_connected
                raise

    first = OfflineReleaseProbe()
    replacement = ProbeClient([status_frame])
    connects = 0

    async def establish(*args: object, **kwargs: object) -> ProbeClient:
        nonlocal connects
        del args, kwargs
        if connects == 0:
            connects += 1
            return first
        assert not first.remote_owned
        connects += 1
        return replacement

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda _hass, address, **_kwargs: BLEDevice(address, "ALLPOWERS R600", {}),
    )

    if link_lost_before_first_release:
        await client_module.async_probe_device(
            hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            timeout=0.1,
        )
        await client_module.async_probe_device(
            hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            timeout=0.1,
        )
        assert connects == 2
        assert first.disconnect_calls == 1
    else:
        with pytest.raises(client_module.ProbeTransportOwnershipError):
            await client_module.async_probe_device(
                hass,
                address=ADDRESS,
                advertised_name="ALLPOWERS R600",
                timeout=0.1,
            )
        for _ in range(2):
            with pytest.raises(client_module.ProbeTransportOwnershipError):
                await client_module.async_probe_device(
                    hass,
                    address=ADDRESS,
                    advertised_name="ALLPOWERS R600",
                    timeout=0.1,
                )
        assert connects == 1
        assert first.disconnect_calls == 3
