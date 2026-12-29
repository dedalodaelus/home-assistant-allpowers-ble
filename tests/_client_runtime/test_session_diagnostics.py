"""Diagnostic observations of production client sessions over fake GATT."""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from custom_components.allpowers_ble.client import PendingOutputTransaction
from custom_components.allpowers_ble.device_client.models import ConnectedRoute
from custom_components.allpowers_ble.hil.write import GrantStore, KEY
from tests._client_runtime.support import (
    _emit_fake_callback,
    connect_client_with_fake_transport,
    make_client,
)
from tests.ha_stubs import FakeClient


@pytest.mark.asyncio
async def test_session_diagnostics_track_readings_and_counter_scope(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes, settings_frame: bytes
) -> None:
    client = make_client()
    client._settings = None
    clock = [100.0]
    first = FakeClient()
    route = ConnectedRoute(
        "local_adapter", "bluez", "bluez_device_path", "private adapter"
    )
    monkeypatch.setattr(client, "_route_provider", lambda _transport: route)
    await connect_client_with_fake_transport(client, first, monkeypatch, clock)
    initial = client.diagnostic_summary()
    assert initial.recovery.transport_retained is False
    assert initial.route.state == "verified"
    assert initial.route.observed_route == "local_adapter"
    assert initial.session.generation == 1
    assert initial.session.status_notifications_in_session == 0
    assert (
        initial.telemetry.status.state == initial.telemetry.settings.state == "absent"
    )
    assert initial.telemetry.status.age_s is None

    _emit_fake_callback(first, status_frame)
    clock[0] = 100.25
    _emit_fake_callback(first, settings_frame)
    clock[0] = 101.53
    fresh = client.diagnostic_summary()
    assert fresh.sampled_monotonic == 101.53
    assert fresh.telemetry.status.state == "current_session_fresh"
    assert fresh.telemetry.status.age_s == 1.5
    assert fresh.telemetry.settings.state == "current_session_fresh"
    assert fresh.telemetry.settings.age_s == 1.3
    assert fresh.session.status_notifications_in_session == 1

    clock[0] = 1500.0
    stale = client.diagnostic_summary()
    assert stale.telemetry.status.state == "current_session_stale"
    assert stale.telemetry.status.age_s == 1400.0
    assert stale.telemetry.settings.state == "current_session_stale"
    assert stale.telemetry.settings.age_s == 1399.8
    assert client.snapshot().statistics.notifications == 2

    first.is_connected = False
    dropped = client.diagnostic_summary()
    assert dropped.session.logical_connected is True
    assert dropped.session.transport_connected is False
    assert dropped.route.state == "none"
    assert dropped.telemetry.status.state == "historical"
    assert dropped.telemetry.status.age_s == 1400.0
    await client._disconnect_client()

    await connect_client_with_fake_transport(client, FakeClient(), monkeypatch, clock)
    replaced = client.diagnostic_summary()
    assert replaced.recovery.transport_retained is False
    assert replaced.session.generation == 2
    assert replaced.session.status_notifications_in_session == 0
    assert (
        replaced.telemetry.status.state
        == replaced.telemetry.settings.state
        == "historical"
    )
    assert replaced.telemetry.status.age_s is None
    stats = client.snapshot().statistics
    assert stats.notifications == 2
    assert stats.connection_attempts == stats.successful_connections == 2
    assert stats.disconnects == 1
    assert make_client().snapshot().statistics.notifications == 0
    assert (
        make_client().diagnostic_summary().session.status_notifications_in_session
        is None
    )

    # Inject old attribution to exercise the guard independently of reconnect clearing it.
    client._connected_route = (1, route)
    unverified = client.diagnostic_summary().route
    assert unverified.state == "unverified"
    assert (
        unverified.observed_route
        is unverified.backend_kind
        is unverified.evidence
        is None
    )
    await client._disconnect_client()


@pytest.mark.asyncio
async def test_diagnostics_leave_overdue_transaction_grants_and_runtime_untouched(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    client = make_client()
    client._config_entry_id = "entry-567"
    grant_store = GrantStore()
    client._hass.data[KEY] = grant_store
    transport = FakeClient()
    await connect_client_with_fake_transport(client, transport, monkeypatch, [100.0])
    _emit_fake_callback(transport, status_frame)
    generation = client.active_session_generation
    assert generation is not None
    grant = grant_store.issue(
        connection_id="connection",
        user_id="user",
        entry_id="entry-567",
        identity="R600",
        hardware="0.3",
        firmware="0.2",
        generation=generation,
        feature="ac_output",
        target=True,
    )
    pending = PendingOutputTransaction(
        session_generation=generation,
        source_version=client._status_version,
        target_dc=False,
        target_ac=True,
        target_light=False,
        sent_monotonic=80.0,
        confirm_deadline_monotonic=90.0,
    )
    client._pending_output_transaction = pending
    publish = Mock()
    client.set_update_callback(publish)
    snapshot = client.snapshot()
    tasks = asyncio.all_tasks()
    writes = list(transport.writes)
    observer = client._observer
    wakeup = client._maintenance_wakeup.is_set()
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(client, "_loop_time", clock)

    first = client.diagnostic_summary()
    assert client.diagnostic_summary() == first
    assert first.pending_operation is True
    assert clock.call_count == 2
    assert snapshot == client.snapshot()
    assert asyncio.all_tasks() == tasks
    assert transport.writes == writes
    assert client._observer is observer
    assert client._maintenance_wakeup.is_set() is wakeup
    assert client._pending_output_transaction is pending
    assert grant.token in grant_store.grants
    publish.assert_not_called()
    await client._disconnect_client()
