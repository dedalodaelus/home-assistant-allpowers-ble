"""Maintenance loop deadline behavior through the live client scheduler."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests._client_runtime.support import connect_fake
from tests._support.bleak_types import (
    require_bleak_characteristic,
    require_bleak_client,
)
from tests._support.client_state import (
    assert_no_active_session_generation,
    assert_no_pending_settings_transaction,
)
from tests.ha_stubs import FakeCharacteristic, FakeClient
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_interval", "stale_timeout", "expected_delay", "expected_deadline"),
    [(10, 20, 10.0, 110.0), (45, 90, 30.0, 130.0)],
    ids=["short-interval", "capped"],
)
async def test_status_poll_retry_delay_is_capped_by_interval(
    status_interval: int,
    stale_timeout: int,
    expected_delay: float,
    expected_deadline: float,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=status_interval,
        stale_timeout=stale_timeout,
        watchdog_timeout=300,
    )
    options.validate()
    client = make_client(options)
    fake = connect_fake(client)
    client._connected_monotonic = 100.0
    client._status_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._last_status_request_monotonic = None
    monkeypatch.setattr(client, "_loop_time", lambda: 100.0)
    waits: list[float | None] = []

    async def fail_request() -> None:
        raise TimeoutError

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_request_maintenance_status", fail_request)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)
    await client._maintenance_loop()

    assert client._status_poll_retry_not_before_monotonic == expected_deadline
    assert waits == [pytest.approx(expected_delay)]
    assert client._last_status_request_monotonic is None
    assert fake.writes == []
    assert not client._disconnect_event.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["in-flight-request", "retry-wait"])
async def test_cancellation_is_not_recorded_as_status_poll_failure(
    phase: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(ConnectionOptions(status_interval=30))
    fake = connect_fake(client)
    client._connected_monotonic = 100.0
    client._status_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    monkeypatch.setattr(client, "_loop_time", lambda: 100.0)

    if phase == "in-flight-request":
        client._last_status_request_monotonic = None
        entered = asyncio.Event()
        never = asyncio.Event()

        async def hold_request() -> None:
            entered.set()
            await never.wait()

        monkeypatch.setattr(client, "_request_maintenance_status", hold_request)
        task = asyncio.create_task(client._maintenance_loop())
        await asyncio.wait_for(entered.wait(), timeout=1)
    else:
        client._status_poll_retry_not_before_monotonic = 130.0
        client._last_status_request_monotonic = 95.0
        waiting = asyncio.Event()
        wait_timeouts: list[float | None] = []
        real_wait = client._wait_for_maintenance_wakeup

        async def observed_wait(timeout: float | None) -> None:
            wait_timeouts.append(timeout)
            waiting.set()
            await real_wait(timeout)

        monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", observed_wait)
        task = asyncio.create_task(client._maintenance_loop())
        await asyncio.wait_for(waiting.wait(), timeout=1)
        assert wait_timeouts == [pytest.approx(30.0)]

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1)

    if phase == "in-flight-request":
        assert client._status_poll_retry_not_before_monotonic is None
    else:
        assert client._status_poll_retry_not_before_monotonic == 130.0
        assert fake.writes == []
    assert not client._disconnect_event.is_set()
    assert client._active_session_generation == 1


@pytest.mark.asyncio
async def test_overdue_poll_on_silently_dropped_transport_does_not_spin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A due poll on a dropped transport must make progress, not busy-retry.

    The logical session is still current, but the transport has disconnected
    and its disconnect callback has not been delivered. The real maintenance
    status request reaches the real pre-write guard, which rejects it. Before
    the #564 correction this repeated every 1 ms without any GATT write.
    """
    options = ConnectionOptions(
        status_interval=30, stale_timeout=60, watchdog_timeout=300
    )
    options.validate()
    client = make_client(options)
    fake = connect_fake(client)
    fake.is_connected = False  # the disconnect callback is never delivered here
    client._connected_monotonic = 100.0
    client._status_monotonic = 125.0
    client._last_packet_monotonic = 125.0
    client._last_status_request_monotonic = 100.0  # ordinary poll due at 130
    now = [130.0]
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])

    write_calls = 0
    original_write = fake.write_gatt_char

    async def counting_write(*args: object, **kwargs: object) -> None:
        nonlocal write_calls
        write_calls += 1
        await original_write(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fake, "write_gatt_char", counting_write)

    status_requests = 0
    real_request_status = client.async_request_status

    async def counting_request_status(**kwargs: object) -> None:
        nonlocal status_requests
        status_requests += 1
        await real_request_status(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(client, "async_request_status", counting_request_status)

    waits: list[float | None] = []
    max_waits = 5

    async def bounded_wait(timeout: float | None) -> None:
        # Independent bound: stop after a fixed number of loop waits, advancing
        # the controlled clock by each requested timeout.
        waits.append(timeout)
        if timeout is not None:
            now[0] += timeout
        if len(waits) >= max_waits:
            client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", bounded_wait)

    await asyncio.wait_for(client._maintenance_loop(), timeout=1)

    assert write_calls == 0
    assert status_requests == 1, waits
    assert all(timeout is None or timeout >= 1.0 for timeout in waits), waits
    assert fake.disconnect_calls == 1
    assert client._active_session_generation is None
    assert client.functional_recovery_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("poll_delay", [0.0, 1.5], ids=["immediate", "delayed"])
async def test_silent_poll_publishes_freshness_at_return_without_changing_cadence(
    poll_delay: float,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=14,
        stale_timeout=15,
        watchdog_timeout=45,
        settings_stale_timeout=60,
        settings_keepalive=False,
    )
    options.validate()
    client = make_client(options)
    fake = connect_fake(client)
    now = [114.0]
    client._connected_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._status_monotonic = 100.0
    client._settings_monotonic = 100.0
    client._last_status_request_monotonic = 100.0
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])
    publications: list[tuple[float, tuple[bool, bool]]] = []
    client.set_update_callback(
        lambda: publications.append((now[0], client._freshness(now[0])))
    )
    original_write = fake.write_gatt_char

    async def delayed_write(
        characteristic: object, data: bytes, *, response: bool
    ) -> None:
        now[0] += poll_delay
        await original_write(characteristic, data, response=response)

    monkeypatch.setattr(fake, "write_gatt_char", delayed_write)
    waits: list[float | None] = []

    async def stop_after_wait(timeout: float | None) -> None:
        waits.append(timeout)
        if timeout is not None:
            now[0] += timeout
            if poll_delay == 0 and now[0] == 115.0:
                now[0] += 0.001
        if poll_delay > 0 or len(waits) == 2:
            client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_wait)
    await client._maintenance_loop()

    if poll_delay == 0:
        assert publications == [
            (114.0, (True, True)),
            (115.001, (False, True)),
        ]
        assert waits == [pytest.approx(1.0), pytest.approx(12.999)]
    else:
        assert publications == [
            (114.0, (True, True)),
            (115.5, (False, True)),
        ]
        assert waits == [pytest.approx(14.0)]
        with pytest.raises(client_module.StateUnavailableError):
            await client.async_set_ac(True)
        assert len(fake.writes) == 1


@pytest.mark.asyncio
async def test_settings_expiry_is_published_after_silent_status_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=14,
        stale_timeout=15,
        watchdog_timeout=45,
        settings_stale_timeout=60,
        settings_keepalive=False,
    )
    options.validate()
    client = make_client(options)
    connect_fake(client)
    now = [114.0]
    client._connected_monotonic = 100.0
    client._last_packet_monotonic = 114.0
    client._status_monotonic = 114.0
    client._settings_monotonic = 55.4
    client._last_status_request_monotonic = 100.0
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])
    publications: list[tuple[float, tuple[bool, bool]]] = []
    client.set_update_callback(
        lambda: publications.append((now[0], client._freshness(now[0])))
    )

    async def delayed_write(*_args: object, **_kwargs: object) -> None:
        now[0] += 1.5

    monkeypatch.setattr(client._client, "write_gatt_char", delayed_write)
    waits: list[float | None] = []

    async def stop_after_wait(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_wait)
    await client._maintenance_loop()

    assert publications == [(114.0, (True, True)), (115.5, (True, False))]
    assert waits == [pytest.approx(13.5)]


@pytest.mark.asyncio
async def test_new_status_during_silent_poll_keeps_published_state_fresh(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=14,
        stale_timeout=15,
        watchdog_timeout=45,
        settings_stale_timeout=60,
        settings_keepalive=False,
    )
    options.validate()
    client = make_client(options)
    fake = connect_fake(client)
    now = [114.0]
    client._connected_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._status_monotonic = 100.0
    client._settings_monotonic = 100.0
    client._last_status_request_monotonic = 100.0
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])
    publications: list[tuple[float, tuple[bool, bool]]] = []
    client.set_update_callback(
        lambda: publications.append((now[0], client._freshness(now[0])))
    )
    original_write = fake.write_gatt_char

    async def delayed_write(
        characteristic: object, data: bytes, *, response: bool
    ) -> None:
        now[0] += 1.5
        await original_write(characteristic, data, response=response)
        notification_characteristic = client._write_characteristic
        assert notification_characteristic is not None
        client._notification_handler(
            notification_characteristic,
            bytearray(status_frame),
        )

    monkeypatch.setattr(fake, "write_gatt_char", delayed_write)
    waits: list[float | None] = []

    async def stop_after_wait(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_wait)
    await client._maintenance_loop()

    assert publications == [(114.0, (True, True)), (115.5, (True, True))]
    assert waits == [pytest.approx(14.0)]
    assert len(fake.writes) == 1


@pytest.mark.asyncio
async def test_keepalive_return_publishes_status_expiry(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=14,
        stale_timeout=15,
        watchdog_timeout=45,
        settings_stale_timeout=120,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    options.validate()
    client = make_client(options)
    fake = connect_fake(client)
    client.__dict__["_device_identity"] = None
    client._settings = None
    now = [100.0]
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])
    notification_characteristic = client._write_characteristic
    assert notification_characteristic is not None
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    name_frame = notification_builder(0x35, b"AP R600 V2.0")
    client._notification_handler(notification_characteristic, bytearray(status_frame))
    client._notification_handler(notification_characteristic, bytearray(settings_frame))
    client._notification_handler(notification_characteristic, bytearray(name_frame))
    assert client._runtime_model_support().capabilities.write_settings_keepalive
    client._last_status_request_monotonic = 114.0
    client._last_settings_keepalive_monotonic = 54.0
    client._initial_settings_keepalive_pending = False
    now[0] = 114.0
    publications: list[tuple[float, tuple[bool, bool]]] = []
    client.set_update_callback(
        lambda: publications.append((now[0], client._freshness(now[0])))
    )
    original_write = fake.write_gatt_char

    async def delayed_write(
        characteristic: object, data: bytes, *, response: bool
    ) -> None:
        now[0] += 1.5
        await original_write(characteristic, data, response=response)

    monkeypatch.setattr(fake, "write_gatt_char", delayed_write)
    waits: list[float | None] = []

    async def stop_after_wait(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_wait)
    await client._maintenance_loop()

    assert publications == [(115.5, (False, True))]
    assert waits == [pytest.approx(12.5)]
    assert len(fake.writes) == 1
    assert client._pending_settings_transaction is not None


@pytest.mark.asyncio
async def test_session_end_during_status_poll_does_not_retry_old_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=14, stale_timeout=15, watchdog_timeout=45
    )
    client = make_client(options)
    fake = connect_fake(client)
    now = [114.0]
    client._connected_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._status_monotonic = 100.0
    client._settings_monotonic = 100.0
    client._last_status_request_monotonic = 100.0
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])
    publications: list[tuple[float, tuple[bool, bool]]] = []
    client.set_update_callback(
        lambda: publications.append((now[0], client._freshness(now[0])))
    )
    original_write = fake.write_gatt_char

    async def end_session_during_write(
        characteristic: object, data: bytes, *, response: bool
    ) -> None:
        now[0] += 1.5
        await original_write(characteristic, data, response=response)
        client._connected = False
        client._active_session_generation = None

    monkeypatch.setattr(fake, "write_gatt_char", end_session_during_write)
    waits: list[float | None] = []

    async def stop_after_wait(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_wait)
    await client._maintenance_loop()

    assert publications == [(114.0, (True, True)), (115.5, (False, False))]
    assert waits == [None]
    assert len(fake.writes) == 1
    assert fake.disconnect_calls == 0
    assert client._active_session_generation is None


@pytest.mark.asyncio
async def test_fresh_replacement_session_is_not_published_as_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=14, stale_timeout=15, watchdog_timeout=45
    )
    client = make_client(options)
    fake = connect_fake(client)
    client._session_generation_counter = 1
    now = [114.0]
    client._connected_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._status_monotonic = 100.0
    client._settings_monotonic = 100.0
    client._last_status_request_monotonic = 100.0
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])
    publications: list[tuple[float, tuple[bool, bool]]] = []
    client.set_update_callback(
        lambda: publications.append((now[0], client._freshness(now[0])))
    )
    original_write = fake.write_gatt_char

    async def replace_session_during_write(
        characteristic: object, data: bytes, *, response: bool
    ) -> None:
        now[0] += 1.5
        await original_write(characteristic, data, response=response)
        client._connected = False
        client._emit_freshness_change(now[0])
        client._activate_session_generation()
        client._connected = True
        client._connected_monotonic = now[0]
        client._last_packet_monotonic = now[0]
        client._status = status()
        client._status_monotonic = now[0]
        client._settings_monotonic = now[0]

    monkeypatch.setattr(fake, "write_gatt_char", replace_session_during_write)
    waits: list[float | None] = []

    async def stop_after_wait(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_wait)
    await client._maintenance_loop()

    assert publications == [
        (114.0, (True, True)),
        (115.5, (False, False)),
        (115.5, (True, True)),
    ]
    assert waits == [pytest.approx(0.001)]
    assert len(fake.writes) == 1
    assert client._active_session_generation == 2


@pytest.mark.asyncio
async def test_watchdog_expiring_during_poll_reconnects_once_next_iteration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=14, stale_timeout=15, watchdog_timeout=45
    )
    client = make_client(options)
    fake = connect_fake(client)
    now = [143.5]
    client._connected_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._status_monotonic = 100.0
    client._settings_monotonic = 100.0
    client._last_status_request_monotonic = 129.5
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])
    original_write = fake.write_gatt_char

    async def delayed_write(
        characteristic: object, data: bytes, *, response: bool
    ) -> None:
        now[0] += 1.5
        await original_write(characteristic, data, response=response)

    monkeypatch.setattr(fake, "write_gatt_char", delayed_write)
    reconnect_reasons: list[str] = []

    async def reconnect(reason: str, *, category: str = "manual") -> None:
        del category
        reconnect_reasons.append(reason)
        client._connected = False
        client._active_session_generation = None

    monkeypatch.setattr(client, "async_reconnect", reconnect)
    waits: list[float | None] = []

    async def advance_to_watchdog(timeout: float | None) -> None:
        waits.append(timeout)
        if timeout is None:
            client._stop_event.set()
        else:
            now[0] += timeout

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", advance_to_watchdog)
    await client._maintenance_loop()

    assert len(reconnect_reasons) == 1
    assert "watchdog expired" in reconnect_reasons[0].lower()
    assert waits == [pytest.approx(0.001), None]
    assert len(fake.writes) == 1
    assert fake.disconnect_calls == 0


@pytest.mark.asyncio
async def test_failed_status_poll_publishes_expiry_and_keeps_retry_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=14,
        stale_timeout=15,
        watchdog_timeout=45,
        settings_stale_timeout=60,
        settings_keepalive=False,
    )
    options.validate()
    client = make_client(options)
    fake = connect_fake(client)
    now = [114.0]
    client._connected_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._status_monotonic = 100.0
    client._settings_monotonic = 100.0
    client._last_status_request_monotonic = 100.0
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])
    publications: list[tuple[float, tuple[bool, bool]]] = []
    client.set_update_callback(
        lambda: publications.append((now[0], client._freshness(now[0])))
    )

    async def fail_request() -> None:
        now[0] += 1.5
        raise TimeoutError

    monkeypatch.setattr(client, "_request_maintenance_status", fail_request)
    waits: list[float | None] = []

    async def stop_after_wait(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_wait)
    await client._maintenance_loop()

    assert publications == [(114.0, (True, True)), (115.5, (False, True))]
    assert client._status_poll_retry_not_before_monotonic == pytest.approx(129.5)
    assert waits == [pytest.approx(14.0)]
    assert fake.writes == []
