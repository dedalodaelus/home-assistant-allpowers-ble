"""Frozen release evidence, exclusive ownership, and release backoff tests."""

from __future__ import annotations

import asyncio
from typing import cast

import pytest
from bleak import BleakClient
from bleak.exc import BleakError

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client import connection
from custom_components.allpowers_ble.device_client import transport_release
from custom_components.allpowers_ble.device_client.models import UnsupportedDeviceError
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests._client_runtime.support import (
    AutoStatusClient,
    Services,
    connect_fake,
    make_client,
)
from tests.ha_stubs import FakeClient
from tests.ha_stubs import FakeDevice


def _assert_client_owned(client: AllpowersBLEClient, expected: object | None) -> None:
    assert client._client is expected


def _assert_reservation_client(
    reservation: client_module._ProbeTransportLease, expected: object | None
) -> None:
    assert reservation.client is expected


def _assert_equal(actual: object, expected: object) -> None:
    assert actual == expected


def _assert_client_release_retryable(client: AllpowersBLEClient) -> None:
    assert client._runtime_failure_reason is None
    assert transport_release.uncertain_release_is_retryable(client)


@pytest.mark.parametrize(
    ("error", "connected_before", "connected_after", "confirmed"),
    [
        (None, True, False, True),
        (BleakError(), False, False, True),
        (BleakError(), True, False, False),
        (TimeoutError(), False, False, False),
        (RuntimeError(), False, False, False),
        (None, True, True, False),
        (BleakError(), False, True, False),
    ],
)
def test_release_decision_requires_frozen_loss_evidence(
    error: BaseException | None,
    connected_before: bool,
    connected_after: bool,
    confirmed: bool,
) -> None:
    assert (
        transport_release.release_is_confirmed(
            error,
            connected_before_first_attempt=connected_before,
            connected_after_attempt=connected_after,
        )
        is confirmed
    )


def test_release_backoff_is_capped_from_first_attempt() -> None:
    assert [transport_release.release_retry_delay(n, 5) for n in range(5)] == [
        1,
        2,
        4,
        5,
        5,
    ]
    assert transport_release.release_retry_delay(0, 0.25) == 0.25
    assert transport_release.release_retry_delay(1024, 60) == 60
    assert transport_release.release_retry_delay(10**100, 60) == 60


@pytest.mark.asyncio
async def test_transport_is_not_reported_retained_while_release_waits_for_operation_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    release_started = asyncio.Event()
    allow_release = asyncio.Event()
    disconnect_requested = asyncio.Event()

    class GatedClient(FakeClient):
        async def disconnect(self) -> None:
            release_started.set()
            await allow_release.wait()
            await super().disconnect()

    transport = connect_fake(client, GatedClient())
    disconnect = client._disconnect_client

    async def tracked_disconnect(**kwargs: object) -> None:
        del kwargs
        disconnect_requested.set()
        await disconnect()

    monkeypatch.setattr(client, "_disconnect_client", tracked_disconnect)
    await client._operation_lock.acquire()
    operation_lock_held = True
    task = asyncio.create_task(transport_release.release_with_retries(client))
    try:
        await asyncio.wait_for(disconnect_requested.wait(), timeout=1)
        _assert_equal(client.active_session_generation, 1)
        assert id(transport) in client._transport_release_states
        _assert_equal(client.diagnostic_summary().recovery.transport_retained, False)

        client._operation_lock.release()
        operation_lock_held = False
        await asyncio.wait_for(release_started.wait(), timeout=1)
        _assert_equal(client.active_session_generation, None)
        _assert_equal(client.diagnostic_summary().recovery.transport_retained, True)
    finally:
        allow_release.set()
        if operation_lock_held:
            client._operation_lock.release()
        await asyncio.wait_for(task, timeout=1)

    _assert_equal(client._client, None)
    _assert_equal(client.diagnostic_summary().recovery.transport_retained, False)


@pytest.mark.asyncio
async def test_locally_cleared_flag_never_opens_second_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(ConnectionOptions(reconnect_max_delay=0.01))
    release_allowed = asyncio.Event()
    connected = FakeClient()
    connected_event = asyncio.Event()
    connect_calls = 0
    generations: list[int] = []
    connected_calls = 0

    async def connect_once() -> None:
        nonlocal connect_calls
        connect_calls += 1
        if connect_calls == 1:
            client._client = connected  # type: ignore[assignment]
            client._connected = True
            client._active_session_generation = 1
            generations.append(1)
            connected_event.set()
            return
        client._active_session_generation = 2
        generations.append(2)
        client._stop_event.set()
        client._disconnect_event.set()

    async def disconnect() -> None:
        nonlocal connected_calls
        connected_calls += 1
        connected.is_connected = False
        if not release_allowed.is_set():
            raise BleakError("proxy unavailable")

    connected.disconnect = disconnect  # type: ignore[method-assign]

    async def immediate_retry_wait(*, after_generation: int, timeout: float) -> bool:
        del after_generation, timeout
        return False

    monkeypatch.setattr(client, "_connect_once", connect_once)
    monkeypatch.setattr(client, "_wait_for_retry_trigger", immediate_retry_wait)
    task = asyncio.create_task(client._connection_loop())
    await asyncio.wait_for(connected_event.wait(), timeout=1)
    client._disconnect_event.set()
    for _ in range(100):
        if connected_calls >= 3:
            break
        await asyncio.sleep(0.005)

    assert connected_calls >= 3
    _assert_client_owned(client, connected)
    _assert_equal(connect_calls, 1)
    _assert_equal(client._runtime_failure_reason, None)
    _assert_equal(
        client.diagnostic_summary().recovery.transport_release_pending,
        True,
    )
    _assert_equal(client.diagnostic_summary().recovery.transport_retained, True)

    release_allowed.set()
    await asyncio.wait_for(task, timeout=1)
    assert connected_calls >= 4
    assert connect_calls == 2
    assert generations == [1, 2]
    assert client._client is None
    _assert_equal(client._runtime_failure_reason, None)
    assert client.diagnostic_summary().recovery.transport_release_pending is False
    assert client.diagnostic_summary().recovery.transport_retained is False


@pytest.mark.asyncio
async def test_cleanup_timeout_or_runtime_error_does_not_confirm_release() -> None:
    client = make_client()
    fake = FakeClient()
    fake.is_connected = False

    async def timeout() -> None:
        raise TimeoutError("slow proxy")

    fake.disconnect = timeout  # type: ignore[method-assign]
    _, timeout_error = await connection._disconnect_transport(
        client, cast(BleakClient, fake), 0.1
    )
    assert isinstance(timeout_error, TimeoutError)

    async def runtime_error() -> None:
        raise RuntimeError("backend teardown failed")

    fake.disconnect = runtime_error  # type: ignore[method-assign]
    _, runtime_failure = await connection._disconnect_transport(
        client, cast(BleakClient, fake), 0.1
    )
    assert isinstance(runtime_failure, RuntimeError)
    assert (
        client._transport_release_states[id(fake)].connected_before_first_attempt
        is False
    )


@pytest.mark.asyncio
async def test_invalidated_client_is_retained_when_cleanup_is_uncertain() -> None:
    client = make_client()
    fake = FakeClient()

    async def fail_after_local_drop() -> None:
        fake.is_connected = False
        raise BleakError("proxy disappeared")

    fake.disconnect = fail_after_local_drop  # type: ignore[method-assign]
    client._active_session_generation = 2
    with pytest.raises(BleakError):
        await connection._discard_invalidated_connection(
            client, cast(BleakClient, fake), 1
        )

    _assert_client_release_retryable(client)
    assert client._client is fake


@pytest.mark.asyncio
async def test_invalidated_cleanup_preserves_a_newer_published_client() -> None:
    client = make_client()
    fake = FakeClient()
    replacement = FakeClient()
    client._active_session_generation = 2
    client._client = cast(BleakClient, replacement)

    async def fail_after_local_drop() -> None:
        fake.is_connected = False
        raise BleakError("stale client cleanup failed")

    fake.disconnect = fail_after_local_drop  # type: ignore[method-assign]
    with pytest.raises(BleakError, match="stale client cleanup failed"):
        await connection._discard_invalidated_connection(
            client, cast(BleakClient, fake), 1
        )

    assert client._client is replacement


@pytest.mark.parametrize("owner_has_client", [False, True])
@pytest.mark.asyncio
async def test_runtime_reservation_retains_client_after_release_error(
    monkeypatch: pytest.MonkeyPatch,
    owner_has_client: bool,
) -> None:
    client = make_client()
    fake = FakeClient()
    if owner_has_client:
        client._client = cast(BleakClient, fake)
    reservation = client_module._ProbeTransportLease(
        owner_kind="runtime", client=cast(BleakClient, fake)
    )
    client._runtime_transport_reservation = reservation

    async def failed_release(*args: object) -> tuple[bool, BaseException]:
        del args
        return False, BleakError("release remains uncertain")

    monkeypatch.setattr(
        client_module._connection, "_disconnect_transport", failed_release
    )
    with pytest.raises(BleakError, match="release remains uncertain"):
        await client._disconnect_client()

    _assert_reservation_client(reservation, fake)
    assert client._client is fake


@pytest.mark.asyncio
async def test_successful_pending_cleanup_confirms_runtime_release() -> None:
    client = make_client()
    fake = FakeClient()
    fake.is_connected = False
    reservation = client_module._ProbeTransportLease(
        owner_kind="runtime", client=cast(BleakClient, fake)
    )
    client._runtime_transport_reservation = reservation
    client_module._probe_transport_leases(client._hass, create=True)[
        client._address
    ] = reservation
    transport_release.state_for(client, cast(BleakClient, fake))
    cleanup_entered = asyncio.Event()
    allow_cleanup = asyncio.Event()

    async def successful_cleanup() -> None:
        cleanup_entered.set()
        await allow_cleanup.wait()

    cleanup_task = asyncio.create_task(successful_cleanup())
    client._track_runtime_cleanup_task(reservation, cleanup_task)
    disconnect_task = asyncio.create_task(client._disconnect_client())
    await asyncio.wait_for(cleanup_entered.wait(), timeout=1)
    allow_cleanup.set()
    await asyncio.wait_for(disconnect_task, timeout=1)
    for _ in range(10):
        if _runtime_reservation_is_clear(client):
            break
        await asyncio.sleep(0)

    _assert_equal(_runtime_reservation_is_clear(client), True)
    _assert_equal(client_module._PROBE_TRANSPORT_LEASES_KEY in client._hass.data, False)


def _runtime_reservation_is_clear(client: AllpowersBLEClient) -> bool:
    return client._runtime_transport_reservation is None


@pytest.mark.asyncio
async def test_runtime_reservation_error_preserves_other_published_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    published = FakeClient()
    reserved = FakeClient()
    client._client = cast(BleakClient, published)
    reservation = client_module._ProbeTransportLease(
        owner_kind="runtime", client=cast(BleakClient, reserved)
    )
    client._runtime_transport_reservation = reservation

    async def no_base_disconnect(self: object, **kwargs: object) -> None:
        del self, kwargs

    async def failed_release(*args: object) -> tuple[bool, BaseException]:
        del args
        return False, BleakError("reserved release remains uncertain")

    monkeypatch.setattr(
        client_module.AllpowersDeviceClient, "_disconnect_client", no_base_disconnect
    )
    monkeypatch.setattr(
        client_module._connection, "_disconnect_transport", failed_release
    )
    with pytest.raises(BleakError, match="reserved release remains uncertain"):
        await client._disconnect_client()

    _assert_reservation_client(reservation, reserved)
    assert client._client is published


@pytest.mark.asyncio
async def test_runtime_reservation_propagates_release_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = FakeClient()
    reservation = client_module._ProbeTransportLease(
        owner_kind="runtime", client=cast(BleakClient, fake)
    )
    client._runtime_transport_reservation = reservation

    async def cancelled_release(*args: object) -> tuple[bool, None]:
        del args
        return True, None

    monkeypatch.setattr(
        client_module._connection, "_disconnect_transport", cancelled_release
    )
    with pytest.raises(asyncio.CancelledError):
        await client._disconnect_client()

    assert reservation.client is None


@pytest.mark.parametrize("expected_generation", [None, 1])
@pytest.mark.asyncio
async def test_reconnect_suppresses_uncertain_release_while_supervisor_is_live(
    monkeypatch: pytest.MonkeyPatch,
    expected_generation: int | None,
) -> None:
    client = make_client()
    fake = FakeClient()
    fake.is_connected = False
    client._client = cast(BleakClient, fake)
    connection_task = asyncio.create_task(asyncio.sleep(10))
    client._connection_task = connection_task
    if expected_generation is not None:
        client._connected = True
        client._active_session_generation = expected_generation

    async def failed_release(**kwargs: object) -> None:
        del kwargs
        raise BleakError("uncertain release")

    monkeypatch.setattr(client, "_disconnect_client", failed_release)
    try:
        await client.async_reconnect(
            "manual", expected_session_generation=expected_generation
        )
    finally:
        connection_task.cancel()
        await asyncio.gather(connection_task, return_exceptions=True)


@pytest.mark.parametrize("expected_generation", [None, 1])
@pytest.mark.asyncio
async def test_reconnect_propagates_release_error_when_transport_is_still_connected(
    monkeypatch: pytest.MonkeyPatch,
    expected_generation: int | None,
) -> None:
    client = make_client()
    fake = FakeClient()
    client._client = cast(BleakClient, fake)
    connection_task = asyncio.create_task(asyncio.sleep(10))
    client._connection_task = connection_task
    if expected_generation is not None:
        client._connected = True
        client._active_session_generation = expected_generation

    async def failed_release(**kwargs: object) -> None:
        del kwargs
        raise BleakError("connected transport release failed")

    monkeypatch.setattr(client, "_disconnect_client", failed_release)
    try:
        with pytest.raises(BleakError, match="connected transport release failed"):
            await client.async_reconnect(
                "manual", expected_session_generation=expected_generation
            )
    finally:
        connection_task.cancel()
        await asyncio.gather(connection_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_proven_proxy_loss_reconnects_with_a_fresh_generation(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    client = make_client(
        ConnectionOptions(
            status_interval=20,
            stale_timeout=60,
            watchdog_timeout=300,
            reconnect_max_delay=0.01,
        )
    )

    class LostProxyClient(AutoStatusClient):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            raise BleakError("proxy is gone")

    first = LostProxyClient(status_frame)
    replacement = AutoStatusClient(status_frame)
    clients = iter((first, replacement))
    connect_calls = 0

    async def establish(*args: object, **kwargs: object) -> AutoStatusClient:
        nonlocal connect_calls
        del args, kwargs
        connect_calls += 1
        return next(clients)

    async def immediate_retry_wait(*, after_generation: int, timeout: float) -> bool:
        del after_generation, timeout
        return False

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_wait_for_retry_trigger", immediate_retry_wait)
    try:
        await client.async_start()
        await asyncio.wait_for(first.notify_started.wait(), timeout=1)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        first_generation = client.active_session_generation
        assert first_generation == 1

        first.is_connected = False
        client._request_disconnect(client._advertisement_generation)
        await asyncio.wait_for(replacement.notify_started.wait(), timeout=2)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)

        assert client.active_session_generation == 2
        assert connect_calls == 2
        assert first.disconnect_calls == 1
        assert client._runtime_failure_count == 0
        _assert_equal(client._runtime_failure_reason, None)
        assert first.writes == [client_module.encode_status_request()]
        assert replacement.writes == [client_module.encode_status_request()]
    finally:
        await client.async_stop()


@pytest.mark.parametrize("disconnect_errors", [False, True])
@pytest.mark.asyncio
async def test_alternate_proxy_waits_for_original_transport_release(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    disconnect_errors: bool,
) -> None:
    client = make_client(
        ConnectionOptions(
            status_interval=20,
            stale_timeout=60,
            watchdog_timeout=300,
            reconnect_max_delay=0.01,
        )
    )
    first_release_entered = asyncio.Event()
    allow_first_release = asyncio.Event()

    class ProxyClient(AutoStatusClient):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            first_release_entered.set()
            if not allow_first_release.is_set():
                self.is_connected = False
                if disconnect_errors:
                    raise BleakError("proxy A release is uncertain")
                await asyncio.Event().wait()
            self.is_connected = False

    first = ProxyClient(status_frame)
    replacement = AutoStatusClient(status_frame)
    proxy_a = FakeDevice()
    proxy_b = FakeDevice()
    selected_device = proxy_a
    established_devices: list[object] = []
    clients = iter((first, replacement))

    async def establish(*args: object, **kwargs: object) -> AutoStatusClient:
        del kwargs
        established_devices.append(args[1])
        return next(clients)

    async def immediate_retry_wait(*, after_generation: int, timeout: float) -> bool:
        del after_generation, timeout
        return False

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: selected_device)
    monkeypatch.setattr(client, "_wait_for_retry_trigger", immediate_retry_wait)
    monkeypatch.setattr(client, "_write_timeout", lambda: 0.01)
    try:
        await client.async_start()
        await asyncio.wait_for(first.notify_started.wait(), timeout=1)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)

        selected_device = proxy_b
        client._request_disconnect(client._advertisement_generation)
        await asyncio.wait_for(first_release_entered.wait(), timeout=1)
        await asyncio.sleep(0.02)
        _assert_equal(established_devices, [proxy_a])
        _assert_equal(client._session_generation_counter, 1)
        _assert_client_owned(client, first)

        for _ in range(100):
            if (
                first.disconnect_calls >= 2
                and client.diagnostic_summary().recovery.transport_release_pending
            ):
                break
            await asyncio.sleep(0.005)

        _assert_equal(first.disconnect_calls >= 2, True)
        _assert_equal(
            client.diagnostic_summary().recovery.transport_release_pending, True
        )
        _assert_equal(client._runtime_failure_reason, None)
        _assert_equal(established_devices, [proxy_a])
        _assert_equal(client._session_generation_counter, 1)

        allow_first_release.set()
        await asyncio.wait_for(replacement.notify_started.wait(), timeout=2)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        _assert_equal(established_devices, [proxy_a, proxy_b])
        _assert_equal(client.active_session_generation, 2)
    finally:
        allow_first_release.set()
        await client.async_stop()


@pytest.mark.parametrize("proven_loss", [False, True])
@pytest.mark.asyncio
async def test_setup_cleanup_distinguishes_proven_and_uncertain_loss(
    monkeypatch: pytest.MonkeyPatch,
    proven_loss: bool,
) -> None:
    client = make_client()
    fake = FakeClient()
    fake.services = Services(characteristics=False)
    if proven_loss:
        fake.is_connected = False

    async def fail_cleanup() -> None:
        fake.is_connected = False
        raise BleakError("proxy release failed")

    fake.disconnect = fail_cleanup  # type: ignore[method-assign]

    async def establish(*args: object, **kwargs: object) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    with pytest.raises(UnsupportedDeviceError, match="Required characteristics"):
        await client._connect_once()

    if proven_loss:
        assert client._client is None
        _assert_equal(client._runtime_failure_reason, None)
    else:
        _assert_client_owned(client, fake)
        _assert_client_release_retryable(client)


@pytest.mark.asyncio
async def test_reconnect_cannot_drop_lease_after_pending_setup_release_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = FakeClient()
    fake.services = Services(characteristics=False)
    release_entered = asyncio.Event()
    allow_release = asyncio.Event()

    async def fail_release() -> None:
        release_entered.set()
        await allow_release.wait()
        fake.is_connected = False
        raise BleakError("proxy release remains uncertain")

    fake.disconnect = fail_release  # type: ignore[method-assign]

    async def establish(*args: object, **kwargs: object) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client.async_start()
    try:
        await asyncio.wait_for(release_entered.wait(), timeout=1)
        reconnect = asyncio.create_task(client.async_reconnect("manual"))
        await asyncio.sleep(0)
        allow_release.set()
        await asyncio.wait_for(reconnect, timeout=1)

        _assert_retained_runtime_lease(client, fake)
    finally:
        try:
            await client.async_stop()
        except BleakError:
            pass

    _assert_retained_runtime_lease(client, fake)


def _assert_retained_runtime_lease(
    client: AllpowersBLEClient, expected: FakeClient
) -> None:
    reservation = client._runtime_transport_reservation
    assert reservation is not None
    _assert_reservation_client(reservation, expected)
    _assert_equal(reservation.release_confirmed, False)
    with pytest.raises(client_module.ProbeTransportOwnershipError):
        client_module._reserve_probe_transport(client._hass, client._address)


@pytest.mark.asyncio
async def test_maintenance_recovery_handles_client_assigned_during_release_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(ConnectionOptions(reconnect_max_delay=1))
    fake = FakeClient()
    release_entered = asyncio.Event()
    allow_release = asyncio.Event()
    calls = 0

    async def fail_release(**kwargs: object) -> None:
        nonlocal calls
        del kwargs
        calls += 1
        if calls == 1:
            release_entered.set()
        await allow_release.wait()
        client._client = cast(BleakClient, fake)
        fake.is_connected = False
        raise BleakError("proxy release remains uncertain")

    monkeypatch.setattr(client, "_disconnect_client", fail_release)
    await client.async_start()
    try:
        reconnect = asyncio.create_task(client.async_reconnect("manual"))
        await asyncio.wait_for(release_entered.wait(), timeout=1)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        recovery = asyncio.create_task(
            client._recover_unexpected_task_failure("maintenance", RuntimeError())
        )
        allow_release.set()
        for _ in range(100):
            if client.diagnostic_summary().recovery.transport_release_pending:
                break
            await asyncio.sleep(0.005)

        _assert_equal(client._runtime_failure_reason, None)
        _assert_equal(
            client.diagnostic_summary().recovery.transport_release_pending, True
        )
        _assert_client_owned(client, fake)
        _assert_equal(calls >= 3, True)
        await asyncio.gather(reconnect, return_exceptions=True)
        recovery.cancel()
        await asyncio.gather(recovery, return_exceptions=True)
    finally:
        client._stop_event.set()
        try:
            await client.async_stop()
        except BleakError:
            pass


@pytest.mark.asyncio
async def test_watchdog_release_errors_are_left_to_one_supervisor_task() -> None:
    client = make_client(ConnectionOptions(reconnect_max_delay=0.01))
    fake = connect_fake(client)
    release_allowed = asyncio.Event()
    calls = 0
    active = 0
    maximum_active = [0]

    async def disconnect() -> None:
        nonlocal calls, active
        calls += 1
        active += 1
        maximum_active[0] = max(maximum_active[0], active)
        try:
            await asyncio.sleep(0)
            fake.is_connected = False
            if not release_allowed.is_set():
                raise BleakError("proxy silent")
        finally:
            active -= 1

    fake.disconnect = disconnect  # type: ignore[method-assign]
    connection_task = asyncio.create_task(asyncio.sleep(10))
    client._connection_task = connection_task
    try:
        await asyncio.gather(
            client.async_reconnect("Transport watchdog expired"),
            client.async_reconnect("Transport watchdog expired"),
        )
        assert client._runtime_failure_count == 0
        _assert_client_owned(client, fake)
        _assert_equal(maximum_active[0], 1)

        release_allowed.set()
        await asyncio.wait_for(transport_release.release_with_retries(client), 1)
        assert client._client is None
        assert client._runtime_failure_count == 0
    finally:
        connection_task.cancel()
        await asyncio.gather(connection_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_stop_keeps_one_final_uncertain_release_attempt() -> None:
    client = make_client()
    fake = connect_fake(client)
    calls = 0

    async def fail_release() -> None:
        nonlocal calls
        calls += 1
        fake.is_connected = False
        raise BleakError("release remains uncertain")

    fake.disconnect = fail_release  # type: ignore[method-assign]
    with pytest.raises(BleakError):
        await client.async_stop()
    assert calls == 1
    _assert_equal(client._runtime_failure_reason, None)
    assert client._client is fake


@pytest.mark.asyncio
async def test_active_release_retry_makes_final_attempt_when_shutdown_wakes_backoff() -> (
    None
):
    client = make_client(ConnectionOptions(reconnect_max_delay=0.1))
    fake = connect_fake(client)
    calls = 0

    async def fail_once_then_release() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            fake.is_connected = False
            asyncio.get_running_loop().call_later(0.01, client._stop_event.set)
            raise BleakError("proxy release pending")

    fake.disconnect = fail_once_then_release  # type: ignore[method-assign]
    await asyncio.wait_for(transport_release.release_with_retries(client), 1)

    assert calls == 2
    assert client._client is None


@pytest.mark.asyncio
async def test_cancellation_during_release_backoff_retains_client_and_ends_retry() -> (
    None
):
    client = make_client(ConnectionOptions(reconnect_max_delay=5))
    fake = connect_fake(client)

    async def fail_release() -> None:
        fake.is_connected = False
        raise BleakError("proxy release remains uncertain")

    fake.disconnect = fail_release  # type: ignore[method-assign]
    retry_task = asyncio.create_task(transport_release.release_with_retries(client))
    try:
        for _ in range(100):
            if client.diagnostic_summary().recovery.transport_release_pending:
                break
            await asyncio.sleep(0.005)
        assert client.diagnostic_summary().recovery.transport_release_pending

        retry_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await retry_task

        _assert_equal(
            client.diagnostic_summary().recovery.transport_release_pending, False
        )
        assert client._client is fake
    finally:
        if not retry_task.done():
            retry_task.cancel()
            await asyncio.gather(retry_task, return_exceptions=True)
