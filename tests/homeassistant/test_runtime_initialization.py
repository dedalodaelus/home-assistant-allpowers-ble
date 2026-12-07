"""Real Home Assistant dependency-boundary tests for runtime BLE startup."""

from __future__ import annotations

import asyncio
from typing import Any

import bleak_retry_connector as brc
from bleak.backends.device import BLEDevice
from homeassistant.core import HomeAssistant
import pytest

from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client.options import ConnectionOptions

pytestmark = pytest.mark.homeassistant


@pytest.mark.asyncio
async def test_runtime_connect_timeout_cancels_stalled_backend(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pinned connector bounds a backend connect that never completes."""
    client = AllpowersBLEClient(
        hass=hass,
        address="00:11:22:33:44:55",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    connect_entered = asyncio.Event()
    connect_cancelled = False
    requested_timeout: float | None = None

    class StalledBackendClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            del args, kwargs

        async def connect(self, **kwargs: Any) -> None:
            nonlocal connect_cancelled, requested_timeout
            requested_timeout = kwargs["timeout"]
            connect_entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                connect_cancelled = True
                raise

    device = BLEDevice("00:11:22:33:44:55", "synthetic", details={})
    monkeypatch.setattr(brc, "BLEAK_SAFETY_TIMEOUT", 0.01)
    monkeypatch.setattr(brc, "BleakClientWithServiceCache", StalledBackendClient)
    monkeypatch.setattr(brc, "calculate_backoff_time", lambda exc: 0.0)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: device)

    with pytest.raises(brc.BleakNotFoundError):
        async with asyncio.timeout(1):
            await client._connect_once()

    assert connect_entered.is_set()
    assert connect_cancelled
    assert requested_timeout == 20.0
    assert client.snapshot().last_error == "BleakNotFoundError: gatt_connection"
    assert client._active_session_generation is None
    assert client._client is None
