"""Client-boundary identity recovery tests with a deterministic fake GATT link."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client.model_support import identify_model
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StateUnavailableError
from tests.ha_stubs import FakeCharacteristic, FakeClient, FakeDevice
from tests.helpers import FakeHass


class _Services:
    """Minimal service-owned GATT characteristics required by the client."""

    def __init__(self) -> None:
        self.notify = FakeCharacteristic(("notify",))
        self.write = FakeCharacteristic(("write-without-response",))
        self.service = SimpleNamespace(get_characteristic=self._get_characteristic)

    def _get_characteristic(self, uuid: str) -> object | None:
        return {
            client_module.NOTIFY_UUID: self.notify,
            client_module.WRITE_UUID: self.write,
        }.get(uuid)

    def get_service(self, uuid: str) -> object | None:
        return self.service if uuid == client_module.SERVICE_UUID else None


@pytest.mark.asyncio
async def test_stale_settings_keep_identity_conflict_read_only_at_gatt_boundary(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    """A matching name cannot clear conflict or authorize TX before fresh settings."""
    clock = [100.0]
    persisted = {"identity": "R600", "conflict": False}
    persistence_events: list[tuple[str, str | bool]] = []

    def persist_identity(identity: str) -> None:
        persistence_events.append(("identity", identity))
        persisted["identity"] = identity

    def persist_conflict(conflicted: bool) -> None:
        persistence_events.append(("conflict", conflicted))
        persisted["conflict"] = conflicted

    client = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="AP R600 V2.0",
        device_identity="R600",
        model_identity_callback=persist_identity,
        identity_conflict_callback=persist_conflict,
        options=ConnectionOptions(stale_timeout=20, settings_stale_timeout=10),
    )
    fake = FakeClient()
    fake.services = _Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_loop_time", lambda: clock[0])
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)

    await client._connect_once()
    assert fake.notification_callback is not None
    notify = fake.notification_callback
    assert fake.writes == [client_module.encode_status_request()]

    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    status_frame = notification_builder(0x01, bytes((0x11, 50, 0, 100, 0, 25, 0, 90)))
    notify(FakeCharacteristic(), bytearray(settings_frame))
    notify(FakeCharacteristic(), bytearray(status_frame))

    assert client._runtime_model_support().verified
    assert client._runtime_model_support().capabilities.write_output_controls
    assert identify_model(
        "VOLIX P1800", hardware_version="0.3", raw_hardware_version=0x03
    ).verified

    client.update_advertisement(SimpleNamespace(name="VOLIX P1800", rssi=-55))
    assert persisted == {"identity": "R600", "conflict": True}
    assert client.snapshot().identity_conflicted
    assert client._pending_model_identity == "VOLIX P1800"

    clock[0] += 11
    notify(FakeCharacteristic(), bytearray(status_frame))
    assert client._freshness(clock[0]) == (True, False)
    assert client._session_hardware_revision == ("0.3", 0x03)

    events_before_matching_name = persistence_events.copy()
    client.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-54))

    assert client._identity_conflicted
    assert client._pending_model_identity == "R600"
    assert client._pending_model_identity_generation == client.active_session_generation
    assert persisted == {"identity": "R600", "conflict": True}
    assert persistence_events == events_before_matching_name
    assert client._freshness(clock[0]) == (True, False)

    writes_before_rejected_command = fake.writes.copy()
    with pytest.raises(
        StateUnavailableError,
        match=r"Unsupported output command for active model profile: identity-conflict-read-only \(ac_output\)",
    ):
        await client.async_set_ac(True)
    assert fake.writes == writes_before_rejected_command

    notify(FakeCharacteristic(), bytearray(settings_frame))
    assert persisted == {"identity": "R600", "conflict": False}
    assert not client.snapshot().identity_conflicted
    assert persistence_events[-2:] == [
        ("conflict", False),
        ("identity", "R600"),
    ]
    assert client._runtime_model_support().capabilities.write_output_controls

    await client.async_set_ac(True)

    assert fake.writes == [
        client_module.encode_status_request(),
        bytes.fromhex("A5 65 00 B1 01 01 00 23 52"),
    ]
    assert client._status is not None and not client._status.ac_enabled
