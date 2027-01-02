"""Active command confirmation deadlines through the connected GATT client."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import (
    StateUnavailableError,
    encode_status_request,
)
from tests._client_runtime.support import (
    connect_client_with_fake_transport,
    make_client,
)
from tests.ha_stubs import FakeCharacteristic, FakeClient
from tests.hil.support.capture_fixtures import _attach_capture, new_capture


async def _connected_client(
    monkeypatch: pytest.MonkeyPatch,
    clock: list[float],
    fake: FakeClient,
    *,
    settings_keepalive: bool = False,
) -> AllpowersBLEClient:
    client = make_client(
        ConnectionOptions(
            status_interval=120,
            stale_timeout=200,
            watchdog_timeout=300,
            settings_stale_timeout=600,
            settings_keepalive=settings_keepalive,
            settings_keepalive_interval=540,
        )
    )
    await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    assert fake.notification_callback is not None
    return client


def _notify(fake: FakeClient, frame: bytes) -> None:
    assert fake.notification_callback is not None
    fake.notification_callback(FakeCharacteristic(), bytearray(frame))


def _control_writes(fake: FakeClient) -> list[bytes]:
    return [frame for frame in fake.writes if frame != encode_status_request()]


@pytest.mark.asyncio
@pytest.mark.parametrize(("group", "timeout"), [("output", 30.0), ("settings", 60.0)])
async def test_silence_expires_submitted_command_from_maintenance_deadline(
    group: str,
    timeout: float,
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
    settings_frame: bytes,
) -> None:
    clock = [100.0]
    station = FakeClient()
    client = await _connected_client(monkeypatch, clock, station)
    _notify(
        station,
        notification_builder(0x01, bytes((0x01, 73, 1, 44, 0, 150, 0, 120))),
    )
    _notify(station, settings_frame)
    capture = new_capture()
    _attach_capture(client, capture)

    if group == "output":
        await client.async_set_ac(True)
    else:
        await client.async_set_eco(False)

    pending = (
        client._pending_output_transaction
        if group == "output"
        else client._pending_settings_transaction
    )
    assert pending is not None
    assert pending.sent_monotonic == 100.0
    assert pending.confirm_deadline_monotonic == 100.0 + timeout
    assert len(_control_writes(station)) == 1

    waits: list[float | None] = []

    async def advance_controlled_clock(delay: float | None) -> None:
        waits.append(delay)
        clock[0] += 0.0 if delay is None else delay
        if any(row["event"] == "transaction_timed_out" for row in capture.events):
            client._stop_event.set()

    monkeypatch.setattr(
        client, "_wait_for_maintenance_wakeup", advance_controlled_clock
    )
    await client._maintenance_loop()

    timeouts = [
        row for row in capture.events if row["event"] == "transaction_timed_out"
    ]
    assert len(timeouts) == 1
    assert timeouts[0]["reason"] == "no_confirming_telemetry"
    assert len(_control_writes(station)) == 1
    assert len(waits) <= 4
    assert waits[0] == pytest.approx(timeout)
    assert client._pending_output_transaction is None
    assert client._pending_settings_transaction is None
    if group == "output":
        assert client._output_blocked_until_version is not None
    else:
        assert client._settings_blocked_until_version is not None
        with pytest.raises(StateUnavailableError, match="ambiguous"):
            await client.async_set_eco(False)
        assert len(_control_writes(station)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_sleeping_maintenance_loop_expires_command_after_write_wakes_it(
    group: str,
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
    settings_frame: bytes,
) -> None:
    from custom_components.allpowers_ble.device_client import transactions

    loop = asyncio.get_running_loop()
    clock = [loop.time()]
    station = FakeClient()
    client = await _connected_client(monkeypatch, clock, station)
    monkeypatch.setattr(transactions, "OUTPUT_CONFIRMATION_TIMEOUT", 0.05)
    monkeypatch.setattr(transactions, "SETTINGS_CONFIRMATION_TIMEOUT", 0.05)
    monkeypatch.setattr(client, "_loop_time", loop.time)
    client._connected_monotonic = loop.time()
    client._last_packet_monotonic = loop.time()
    client._status_monotonic = loop.time()
    client._settings_monotonic = loop.time()
    client._last_status_request_monotonic = loop.time()
    _notify(
        station,
        notification_builder(0x01, bytes((0x01, 73, 1, 44, 0, 150, 0, 120))),
    )
    _notify(station, settings_frame)
    capture = new_capture()
    _attach_capture(client, capture)
    client._maintenance_wakeup.clear()

    entered_wait = asyncio.Event()
    wait_timeouts: list[float | None] = []
    real_wait = client._wait_for_maintenance_wakeup

    async def observe_real_wait(timeout: float | None) -> None:
        wait_timeouts.append(timeout)
        entered_wait.set()
        if any(row["event"] == "transaction_timed_out" for row in capture.events):
            client._stop_event.set()
            return
        await real_wait(timeout)

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", observe_real_wait)
    maintenance = asyncio.create_task(client._maintenance_loop())
    await asyncio.wait_for(entered_wait.wait(), timeout=1)
    assert wait_timeouts[0] is not None and wait_timeouts[0] > 1

    if group == "output":
        await client.async_set_ac(True)
    else:
        await client.async_set_eco(False)

    try:
        await asyncio.wait_for(client._stop_event.wait(), timeout=1)
    finally:
        client._stop_event.set()
        client._wake_maintenance_loop()
        await maintenance
    timeouts = [
        row for row in capture.events if row["event"] == "transaction_timed_out"
    ]
    assert len(timeouts) == 1
    assert timeouts[0]["reason"] == "no_confirming_telemetry"
    assert len(_control_writes(station)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("elapsed", "confirmed"), [(30.0, True), (30.001, False)])
async def test_confirmation_deadline_accepts_boundary_and_rejects_late_packet(
    elapsed: float,
    confirmed: bool,
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
    settings_frame: bytes,
) -> None:
    clock = [100.0]
    station = FakeClient()
    client = await _connected_client(monkeypatch, clock, station)
    _notify(
        station,
        notification_builder(0x01, bytes((0x01, 73, 1, 44, 0, 150, 0, 120))),
    )
    _notify(station, settings_frame)
    client._initial_settings_keepalive_pending = False
    capture = new_capture()
    _attach_capture(client, capture)

    await client.async_set_ac(True)
    clock[0] = 100.0 + elapsed
    matching = notification_builder(
        0x01, bytes((0x03, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78))
    )
    _notify(station, matching)

    transaction_events = [
        row["event"]
        for row in capture.events
        if row["event"] in {"transaction_confirmed", "transaction_timed_out"}
    ]
    assert transaction_events == [
        "transaction_confirmed" if confirmed else "transaction_timed_out"
    ]
    assert client._pending_output_transaction is None
    if confirmed:
        assert client._output_blocked_until_version is None
    else:
        # A late but valid packet is a new write base, never a confirmation.
        assert client._output_blocked_until_version is None
    assert len(_control_writes(station)) == 1


def test_maintenance_deadline_expires_only_after_exact_boundary() -> None:
    from custom_components.allpowers_ble.device_client.api import (
        has_pending_transaction,
    )
    from custom_components.allpowers_ble.device_client import transactions

    client = make_client(ConnectionOptions())
    # A directly installed pending transaction isolates the timer boundary.
    from custom_components.allpowers_ble.device_client.decisions.transactions import (
        PendingOutputTransaction,
        TransactionPhase,
    )

    client._active_session_generation = 1
    client._status_version = 4
    client._pending_output_transaction = PendingOutputTransaction(
        session_generation=1,
        source_version=4,
        target_dc=False,
        target_ac=True,
        target_light=True,
        sent_monotonic=100.0,
        confirm_deadline_monotonic=130.0,
        phase=TransactionPhase.AWAITING_CONFIRMATION,
        observation_id="boundary-test",
        issuing_profile="test",
        candidate_validator=lambda *_args: True,
    )

    transactions._expire_confirmation_deadlines(client, 130.0)
    assert client._pending_output_transaction is not None

    transactions._expire_confirmation_deadlines(client, 130.001)
    assert has_pending_transaction(client) is True
    assert client._pending_output_transaction is None


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [False, True], ids=["manual", "automatic"])
async def test_manual_and_automatic_keepalive_expire_without_resending(
    automatic: bool,
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
    settings_frame: bytes,
) -> None:
    clock = [100.0]
    station = FakeClient()
    client = await _connected_client(
        monkeypatch, clock, station, settings_keepalive=automatic
    )
    _notify(
        station,
        notification_builder(0x01, bytes((0x01, 73, 1, 44, 0, 150, 0, 120))),
    )
    _notify(station, settings_frame)
    capture = new_capture()
    _attach_capture(client, capture)

    await client.async_send_settings_keepalive(
        expected_session_generation=(
            client._active_session_generation if automatic else None
        ),
        automatic=automatic,
    )
    pending = client._pending_settings_transaction
    assert pending is not None
    assert pending.confirm_deadline_monotonic == 160.0
    assert len(_control_writes(station)) == 1

    monkeypatch.setattr(client, "_loop_time", lambda: clock[0])
    waits: list[float | None] = []

    async def advance_controlled_clock(delay: float | None) -> None:
        waits.append(delay)
        clock[0] += 0.0 if delay is None else delay
        if any(row["event"] == "transaction_timed_out" for row in capture.events):
            client._stop_event.set()

    monkeypatch.setattr(
        client, "_wait_for_maintenance_wakeup", advance_controlled_clock
    )
    await client._maintenance_loop()

    assert (
        len([row for row in capture.events if row["event"] == "transaction_timed_out"])
        == 1
    )
    assert client._pending_settings_transaction is None
    assert client._settings_blocked_until_version is not None
    assert len(_control_writes(station)) == 1
    assert waits[0] == pytest.approx(60.0)


@pytest.mark.asyncio
async def test_reentrant_deadline_notification_expires_each_group_once(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
    settings_frame: bytes,
) -> None:
    from custom_components.allpowers_ble.device_client import transactions

    clock = [100.0]
    station = FakeClient()
    client = await _connected_client(monkeypatch, clock, station)
    _notify(
        station,
        notification_builder(0x01, bytes((0x01, 73, 1, 44, 0, 150, 0, 120))),
    )
    _notify(station, settings_frame)
    capture = new_capture()
    _attach_capture(client, capture)

    await client.async_set_ac(True)
    await client.async_set_eco(False)
    await asyncio.sleep(0)
    assert client._pending_output_transaction is not None
    assert client._pending_settings_transaction is not None

    original_emit_update = client._emit_update
    reentered = False

    def reentrant_emit_update() -> None:
        nonlocal reentered
        if not reentered:
            reentered = True
            transactions._expire_confirmation_deadlines(client, 200.0)
        original_emit_update()

    monkeypatch.setattr(client, "_emit_update", reentrant_emit_update)
    transactions._expire_confirmation_deadlines(client, 200.0)

    timed_out = [
        row for row in capture.events if row["event"] == "transaction_timed_out"
    ]
    assert reentered
    assert len(timed_out) == 2
    assert {row["transaction_kind"] for row in timed_out} == {
        "output",
        "settings",
    }
    pending_attributes = (
        "_pending_output_transaction",
        "_pending_settings_transaction",
    )
    assert tuple(getattr(client, name) for name in pending_attributes) == (None, None)
    assert len(_control_writes(station)) == 2


@pytest.mark.asyncio
async def test_valid_status_after_timer_expiry_recovers_base_without_replay(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
    settings_frame: bytes,
) -> None:
    clock = [100.0]
    station = FakeClient()
    client = await _connected_client(monkeypatch, clock, station)
    initial = notification_builder(0x01, bytes((0x01, 73, 1, 44, 0, 150, 0, 120)))
    _notify(station, initial)
    _notify(station, settings_frame)
    capture = new_capture()
    _attach_capture(client, capture)

    await client.async_set_ac(True)
    clock[0] = 130.001

    async def stop_after_expiration(timeout: float | None) -> None:
        del timeout
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_expiration)
    await client._maintenance_loop()

    with pytest.raises(StateUnavailableError, match="ambiguous"):
        await client.async_set_dc(False)
    assert len(_control_writes(station)) == 1

    # This status arrives after the timer already recorded the timeout. It is
    # valid as a fresh base, but it does not restore the submitted AC target.
    _notify(station, initial)
    await client.async_set_dc(False)

    assert len(_control_writes(station)) == 2
    assert _control_writes(station)[1] == bytes.fromhex("a56500b10101000071")
    assert [
        row["event"]
        for row in capture.events
        if row["event"] == "transaction_timed_out"
    ] == ["transaction_timed_out"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("group", "timeout"), [("output", 30.0), ("settings", 60.0)])
async def test_confirmation_window_starts_after_slow_gatt_write(
    group: str,
    timeout: float,
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
    settings_frame: bytes,
) -> None:
    clock = [100.0]
    station = FakeClient()
    client = await _connected_client(monkeypatch, clock, station)
    _notify(
        station,
        notification_builder(0x01, bytes((0x01, 73, 1, 44, 0, 150, 0, 120))),
    )
    _notify(station, settings_frame)
    original_write = station.write_gatt_char

    async def slow_write(*args: Any, **kwargs: Any) -> None:
        await original_write(*args, **kwargs)
        if bytes(args[1]) != encode_status_request():
            clock[0] += 8.0

    monkeypatch.setattr(station, "write_gatt_char", slow_write)
    if group == "output":
        await client.async_set_ac(True)
    else:
        await client.async_set_eco(False)
    pending = (
        client._pending_output_transaction
        if group == "output"
        else client._pending_settings_transaction
    )

    assert pending is not None
    assert pending.sent_monotonic == 100.0
    assert pending.confirm_deadline_monotonic == 108.0 + timeout
    assert pending.confirm_deadline_monotonic - clock[0] == timeout
