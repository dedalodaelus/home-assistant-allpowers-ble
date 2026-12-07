"""Assertions for mutable client state after awaited runtime transitions."""

from __future__ import annotations

from custom_components.allpowers_ble.client import AllpowersBLEClient
from tests.ha_stubs import FakeClient


def assert_client_transport_released(client: AllpowersBLEClient) -> None:
    """Assert cleanup released the live Bleak transport after an async boundary."""
    assert client._client is None


def assert_no_pending_settings_transaction(client: AllpowersBLEClient) -> None:
    """Assert a recovery path did not retain a settings transaction."""
    assert client._pending_settings_transaction is None


def assert_no_active_session_generation(client: AllpowersBLEClient) -> None:
    """Assert an async disconnect transition invalidated its session generation."""
    assert client.active_session_generation is None


def assert_client_telemetry_present(client: AllpowersBLEClient) -> None:
    """Assert both telemetry streams were restored by an async reconnect."""
    assert client._status_monotonic is not None
    assert client._settings_monotonic is not None


def active_session_generation(client: AllpowersBLEClient) -> int | None:
    """Read session generation after an awaited runtime transition."""
    return client.active_session_generation


def assert_fake_transport_disconnected(client: FakeClient) -> None:
    """Assert the fake transport's connection state after async cleanup."""
    assert not client.is_connected
