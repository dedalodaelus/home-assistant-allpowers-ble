"""Maintenance loop deadline behavior through the live client scheduler."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests.ha_stubs import FakeCharacteristic, FakeClient
from tests.helpers import FakeHass, settings, status
from tests._support.bleak_types import (
    require_bleak_characteristic,
    require_bleak_client,
)
from tests._support.client_state import (
    assert_no_active_session_generation,
    assert_no_pending_settings_transaction,
)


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
        settings_stale_timeout=60,
        settings_keepalive=False,
    )
    options.validate()
    client = make_client(options)
    client._connected = True
    client._connected_monotonic = 40.0
    client._last_status_request_monotonic = 100.0
    client._status = status()
    now = 100.0

    if deadline_kind == "settings_freshness":
        # Settings become stale at 110; ordinary poll and status freshness are 115.
        client._status_monotonic = 95.0
        client._last_packet_monotonic = 100.0
        client._settings_monotonic = 50.0
    else:
        # Status watchdog is 110 while recent settings packets keep transport alive;
        # the ordinary status poll would otherwise wait until 115.
        client._status_monotonic = 60.0
        client._last_packet_monotonic = 99.0
        client._settings_monotonic = 99.0

    monkeypatch.setattr(client, "_loop_time", lambda: now)
    waits: list[float | None] = []

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert waits == [pytest.approx(10.0)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("confirmation_pending", "expected_action"),
    [(True, "reconnect"), (False, "poll")],
    ids=["pending-settings-renews-session", "fresh-settings-polls-status"],
)
async def test_keepalive_recovery_with_conflicting_model_identity(
    confirmation_pending: bool,
    expected_action: str,
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        stale_timeout=120,
        watchdog_timeout=300,
        settings_stale_timeout=180,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    options.validate()
    client = make_client(options)
    client._device_identity = "R600"
    fake = FakeClient()
    client._client = require_bleak_client(fake)
    client._write_characteristic = require_bleak_characteristic(FakeCharacteristic())
    client._connected = True
    client._active_session_generation = 1
    client._disconnect_event.clear()
    client._connected_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._status = status()
    client._status_monotonic = 100.0
    client._settings_monotonic = 100.0
    client._last_status_request_monotonic = 100.0
    client._initial_settings_keepalive_pending = False
    clock = [100.0]
    monkeypatch.setattr(client, "_loop_time", lambda: clock[0])
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    waits: list[float | None] = []

    async def stop_after_iteration(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_iteration)

    original_settings_write: bytes | None = None
    original_settings_version = client._settings_version
    if confirmation_pending:
        await client.async_set_eco(False)
        pending = client._pending_settings_transaction
        assert pending is not None
        assert len(fake.writes) == 1
        original_settings_write = fake.writes[0]
        original_settings_version = client._settings_version

    generation = client._active_session_generation
    conflicting_name = notification_builder(0x35, b"AP R1500 LITE")
    client._notification_handler(
        require_bleak_characteristic(FakeCharacteristic()), bytearray(conflicting_name)
    )
    support = client._runtime_model_support()
    assert client._identity_conflicted
    assert support.supported
    assert not support.capabilities.write_settings_keepalive
    assert client._settings_keepalive_authorization_pending(support)
    assert client._settings_monotonic == 100.0
    assert client._active_session_generation == generation

    clock[0] = 160.0
    client._notification_handler(
        require_bleak_characteristic(FakeCharacteristic()), bytearray(status_frame)
    )
    assert client._settings_monotonic == 100.0
    assert client._status_monotonic == 160.0

    await client._maintenance_loop()

    if expected_action == "reconnect":
        assert original_settings_write is not None
        assert fake.writes == [original_settings_write]
        assert fake.disconnect_calls == 1
        assert not client._connected
        assert_no_active_session_generation(client)
        assert_no_pending_settings_transaction(client)
        assert client._settings_blocked_until_version is None
        assert client._settings_version == original_settings_version
        assert waits == [None]
    else:
        assert fake.writes == [client_module.encode_status_request()]
        assert fake.disconnect_calls == 0
        assert client._connected
        assert client._active_session_generation == generation
        assert client._pending_settings_transaction is None
        retry_deadline = client._settings_keepalive_retry_not_before_monotonic
        assert retry_deadline is not None
        assert retry_deadline == pytest.approx(180.0)
        assert clock[0] < retry_deadline <= clock[0] + options.status_interval
        assert waits == [pytest.approx(20.0)]
