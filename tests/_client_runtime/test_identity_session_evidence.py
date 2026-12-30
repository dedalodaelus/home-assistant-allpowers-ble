"""Identity conflict resolution requires evidence from a live GATT session."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.device_client import setup as runtime_setup
from tests._client_runtime.support import (
    Services,
    connect_client_with_fake_transport,
    make_client,
)
from tests._support.s700_station import S700Station
from tests.ha_stubs import FakeDevice


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("gap_name", "should_resolve"),
    [
        ("AP S700 V2.0", True),
        ("ALLPOWERS R600", False),
        ("AP S300", False),
        (None, False),
    ],
)
@pytest.mark.parametrize("gap_state", ["disconnected", "connecting", "disconnecting"])
async def test_passive_identity_conflict_requires_status_from_reconnected_session(
    monkeypatch: pytest.MonkeyPatch,
    gap_state: str,
    gap_name: str | None,
    should_resolve: bool,
) -> None:
    """A gap advertisement alone cannot use old telemetry to clear conflict."""
    client = make_client(name="AP S700 V2.0")
    persisted_conflicts: list[bool] = []
    client._identity_conflict_callback = persisted_conflicts.append
    station = S700Station()
    clock = [1.0]
    await connect_client_with_fake_transport(client, station, monkeypatch, clock)

    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-55))
    assert client._identity_conflicted
    assert persisted_conflicts == [True]
    assert not client._runtime_model_support().capabilities.write_output_controls
    if gap_state == "disconnected":
        await client._disconnect_client()
    elif gap_state == "connecting":
        await client._disconnect_client()
        client._activate_session_generation()
    else:
        client._request_disconnect(client._retry_route_generation)

    # The old status remains inside stale_timeout, but it belongs to no live
    # generation and cannot authorize resolution from a later advertisement.
    clock[0] += 0.1
    client.update_advertisement(SimpleNamespace(name=gap_name, rssi=-54))

    assert client._identity_conflicted
    assert persisted_conflicts == [True]

    next_station = S700Station(emit_initial_status=False)
    next_station.services = Services()

    async def establish_next_session(*args: object, **kwargs: object) -> S700Station:
        del args, kwargs
        return next_station

    monkeypatch.setattr(client_module, "establish_connection", establish_next_session)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    if gap_state == "disconnecting":
        await client._disconnect_client()
    elif gap_state == "connecting":
        # Model the blocked connection attempt ending before the next retry.
        client._active_session_generation = None

    # The supervisor clears a completed disconnect signal before reconnecting.
    client._disconnect_event.clear()
    await client._connect_once()
    assert client._identity_conflicted
    assert persisted_conflicts == [True]

    next_station.emit_status()

    assert client._identity_conflicted is (not should_resolve)
    assert persisted_conflicts == ([True, False] if should_resolve else [True])
    await client._disconnect_client()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_mode", ["connect", "notify", "timeout", "cancel"])
async def test_candidate_survives_failed_attempt_and_resolves_on_next_session(
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
) -> None:
    client = make_client(name="AP S700 V2.0")
    persisted_conflicts: list[bool] = []
    client._identity_conflict_callback = persisted_conflicts.append
    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-55))
    client.update_advertisement(SimpleNamespace(name="AP S700 V2.0", rssi=-54))
    assert persisted_conflicts == [True]

    notify_entered = asyncio.Event()

    class RetryStation(S700Station):
        notify_attempts = 0

        async def start_notify(self, characteristic: object, callback: object) -> None:
            self.notify_attempts += 1
            if self.notify_attempts == 1 and failure_mode in {"timeout", "cancel"}:
                notify_entered.set()
                await asyncio.Event().wait()
            if self.notify_attempts == 1 and failure_mode == "notify":
                raise RuntimeError("synthetic notification subscription failure")
            await super().start_notify(characteristic, callback)  # type: ignore[arg-type]

    station = RetryStation()
    station.services = Services()
    attempts = 0

    async def establish(*args: object, **kwargs: object) -> S700Station:
        nonlocal attempts
        del args, kwargs
        attempts += 1
        if failure_mode == "connect" and attempts == 1:
            raise RuntimeError("synthetic connection failure")
        return station

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    if failure_mode == "timeout":
        monkeypatch.setattr(runtime_setup, "RUNTIME_GATT_SETUP_TIMEOUT", 0.01)

    if failure_mode == "cancel":
        first_attempt = asyncio.create_task(client._connect_once())
        await asyncio.wait_for(notify_entered.wait(), timeout=1)
        first_attempt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first_attempt
    else:
        expected_error = {
            "connect": "synthetic connection failure",
            "notify": "synthetic notification subscription failure",
            "timeout": "GATT setup deadline expired",
        }[failure_mode]
        with pytest.raises((RuntimeError, TimeoutError), match=expected_error):
            await client._connect_once()
    assert client._identity_conflicted
    assert client._pending_model_identity == "S700 V2.0"

    # The connection supervisor clears an attempt's disconnect signal before
    # starting its retry.
    client._disconnect_event.clear()
    await client._connect_once()

    assert attempts == 2
    assert (
        client._identity_conflicted,
        client._device_identity,
        persisted_conflicts,
        station.writes,
    ) == (False, "S700 V2.0", [True, False], [])
    await client._disconnect_client()


def test_candidate_from_ended_session_is_bound_to_the_next_generation() -> None:
    client = make_client(name="AP S700 V2.0")
    client._pending_model_identity = "S700 V2.0"
    client._pending_model_identity_generation = 12
    client._session_generation_counter = 12
    client._active_session_generation = None

    generation = client._activate_session_generation()

    assert client._pending_model_identity == "S700 V2.0"
    assert client._pending_model_identity_generation == generation


def test_candidate_is_discarded_when_another_generation_is_still_active() -> None:
    client = make_client(name="AP S700 V2.0")
    client._pending_model_identity = "S700 V2.0"
    client._pending_model_identity_generation = 12
    client._session_generation_counter = 12
    client._active_session_generation = 12

    client._activate_session_generation()

    assert (
        client._pending_model_identity,
        client._pending_model_identity_generation,
    ) == (None, None)
