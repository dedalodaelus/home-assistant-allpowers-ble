"""Maintenance loop deadline behavior through the live client scheduler."""

from __future__ import annotations

import pytest

from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.options import ConnectionOptions
from tests.helpers import FakeHass, settings, status


def make_client(options: ConnectionOptions) -> AllpowersBLEClient:
    client = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=options,
    )
    client._settings = settings()
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("deadline_kind", ["settings_freshness", "status_watchdog"])
async def test_maintenance_loop_wakes_for_freshness_and_watchdog_deadlines(
    deadline_kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=15,
        watchdog_timeout=45 if deadline_kind == "settings_freshness" else 50,
        stale_timeout=20,
        settings_stale_timeout=50 if deadline_kind == "settings_freshness" else 120,
        settings_keepalive=False,
    )
    client = make_client(options)
    client._connected = True
    client._connected_monotonic = 90.0
    client._last_status_request_monotonic = 100.0
    client._status = status()
    now = 100.0

    if deadline_kind == "settings_freshness":
        # Settings become stale at 110; ordinary poll and status freshness are 115.
        client._status_monotonic = 95.0
        client._last_packet_monotonic = 100.0
        client._settings_monotonic = 60.0
    else:
        # Status watchdog is 110 while recent settings packets keep transport alive;
        # the ordinary status poll would otherwise wait until 115.
        client._status_monotonic = 60.0
        client._last_packet_monotonic = 95.0
        client._settings_monotonic = 99.0

    monkeypatch.setattr(client, "_loop_time", lambda: now)
    waits: list[float | None] = []

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert waits == [pytest.approx(10.0)]
