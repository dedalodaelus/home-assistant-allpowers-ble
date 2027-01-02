"""Connection-loop, maintenance, probing, and lifecycle tests."""

from __future__ import annotations

import asyncio
from time import monotonic
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import (
    NotConnectedError,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.device_client.reconnect import observe_retry_route
from custom_components.allpowers_ble.protocol import StateUnavailableError

from tests.ha_stubs import (
    FakeBleakError,
    FakeCharacteristic,
    FakeClient,
    FakeDevice,
)
from tests.helpers import settings


from tests._client_runtime.support import (
    IterationStop,
    Services,
    _fresh_device_matches,
    _runtime_status_battery_percentage,
    connect_client_with_fake_transport,
    connect_fake,
    make_client,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["bleak", "timeout"])
async def test_automatic_keepalive_failed_write_does_not_confirm_settings(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = make_client(ConnectionOptions(settings_keepalive=True, status_interval=20))
    fake = connect_fake(client)
    now = 100.0
    client._connected_monotonic = now
    client._settings_monotonic = now
    client._status_monotonic = now
    client._last_packet_monotonic = now
    client._last_status_request_monotonic = now
    monkeypatch.setattr(client, "_loop_time", lambda: now)
    fake.raise_on_write = (
        FakeBleakError("keepalive failed")
        if failure == "bleak"
        else TimeoutError("keepalive timed out")
    )
    waits: list[float | None] = []

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)
    await client._maintenance_loop()
    assert fake.writes == []
    assert client._disconnect_event.is_set()
    assert client._pending_settings_transaction is None
    assert client._settings_blocked_until_version == client._settings_version + 1
    assert client._last_settings_keepalive_monotonic is None
    assert client._statistics.write_errors == 1
    assert waits == [pytest.approx(20.0)]


@pytest.mark.asyncio
async def test_maintenance_keepalive_is_not_starved_by_due_status_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=60,
        watchdog_timeout=300,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    client._connected = True
    client._active_session_generation = 1
    client._connected_monotonic = 100.0
    client._status_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._last_status_request_monotonic = 100.0
    client._settings = settings()
    client._settings_monotonic = 100.0
    client._last_settings_keepalive_monotonic = 100.0
    client._initial_settings_keepalive_pending = False
    now = 160.0
    calls: list[str] = []

    def loop_time() -> float:
        return now

    async def send_keepalive(
        *, expected_session_generation: int | None = None, automatic: bool = False
    ) -> None:
        assert expected_session_generation == 1
        assert automatic
        calls.append("keepalive")
        client._last_settings_keepalive_monotonic = now

    async def request_status(
        *,
        expected_session_generation: int | None = None,
        _maintenance_poll_id: int | None = None,
    ) -> None:
        assert _maintenance_poll_id is not None
        if expected_session_generation is not None:
            assert expected_session_generation == 1
        calls.append("status")
        client._last_status_request_monotonic = now

    async def wait_for_wakeup(timeout: float | None) -> None:
        if len(calls) == 2:
            client._stop_event.set()

    client._loop_time = loop_time  # type: ignore[method-assign]
    monkeypatch.setattr(client, "async_send_settings_keepalive", send_keepalive)
    monkeypatch.setattr(client, "async_request_status", request_status)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert calls == ["keepalive", "status"]


@pytest.mark.asyncio
async def test_due_keepalive_runs_while_status_poll_retry_is_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=60,
        stale_timeout=120,
        watchdog_timeout=300,
        settings_keepalive=True,
        settings_keepalive_interval=60,
        settings_stale_timeout=120,
    )
    options.validate()
    client = make_client(options)
    client._connected = True
    client._active_session_generation = 1
    for field in (
        "_connected_monotonic",
        "_status_monotonic",
        "_last_packet_monotonic",
        "_settings_monotonic",
    ):
        setattr(client, field, 100.0)
    client._settings = settings()
    client._last_status_request_monotonic = 40.0
    client._last_settings_keepalive_monotonic = 40.0
    client._initial_settings_keepalive_pending = False
    client._status_poll_retry_not_before_monotonic = 130.0
    now = [100.0]
    calls: list[str] = []
    waits: list[float | None] = []

    def loop_time() -> float:
        return now[0]

    async def send_keepalive(
        *, expected_session_generation: int | None = None, automatic: bool = False
    ) -> None:
        assert expected_session_generation == 1
        assert automatic
        calls.append("keepalive")
        client._last_settings_keepalive_monotonic = now[0]

    async def request_status(
        *,
        expected_session_generation: int | None = None,
        _maintenance_poll_id: int | None = None,
    ) -> None:
        assert expected_session_generation == 1
        assert _maintenance_poll_id is not None
        calls.append("status")
        client._last_status_request_monotonic = now[0]

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        if len(waits) == 1:
            now[0] = 101.0
        elif len(waits) == 2:
            now[0] = 130.0
        elif len(waits) == 3:
            client._stop_event.set()
        else:
            raise AssertionError("maintenance loop waited more than three times")

    client._loop_time = loop_time  # type: ignore[method-assign]
    monkeypatch.setattr(client, "async_send_settings_keepalive", send_keepalive)
    monkeypatch.setattr(client, "async_request_status", request_status)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)
    await client._maintenance_loop()

    assert calls == ["keepalive", "status"]
    assert waits == [pytest.approx(30.0), pytest.approx(29.0), pytest.approx(30.0)]
    assert client._status_poll_retry_not_before_monotonic is None


def test_next_maintenance_deadline_prefers_earliest_deadline() -> None:
    options = ConnectionOptions(
        status_interval=60,
        watchdog_timeout=120,
        settings_keepalive=False,
        stale_timeout=300,
    )
    client = make_client(options)
    client._connected = True
    now = 100.0
    client._connected_monotonic = 50.0
    client._last_packet_monotonic = 70.0
    client._last_status_request_monotonic = 80.0

    deadline = client._next_maintenance_deadline(now)

    assert deadline == pytest.approx(140.0)


def test_next_maintenance_deadline_handles_simultaneous_deadlines() -> None:
    options = ConnectionOptions(
        status_interval=30,
        watchdog_timeout=30,
        settings_keepalive=False,
    )
    client = make_client(options)
    client._connected = True
    now = 100.0
    client._connected_monotonic = 90.0
    client._last_packet_monotonic = 90.0
    client._last_status_request_monotonic = 90.0

    deadline = client._next_maintenance_deadline(now)

    assert deadline == pytest.approx(120.0)


def test_next_maintenance_deadline_keepalive_initial_uses_now() -> None:
    options = ConnectionOptions(settings_keepalive=True, status_interval=300)
    client = make_client(options)
    now = 100.0
    client._last_status_request_monotonic = 10_000.0
    client._initial_settings_keepalive_pending = True
    client._settings = settings()
    client._settings_monotonic = now

    deadline = client._next_maintenance_deadline(now)

    assert deadline == pytest.approx(now)


def test_next_maintenance_deadline_covers_false_branches() -> None:
    options = ConnectionOptions(
        settings_keepalive=True,
        status_interval=30,
        stale_timeout=10,
        settings_stale_timeout=10,
    )
    client = make_client(options)
    now = 100.0
    client._connected_monotonic = None
    client._status_monotonic = now - 20.0
    client._last_packet_monotonic = None
    client._last_status_request_monotonic = 50.0
    client._initial_settings_keepalive_pending = False
    client._settings = None
    client._settings_monotonic = now - 20.0
    client._last_settings_keepalive_monotonic = None

    deadline = client._next_maintenance_deadline(now)

    assert deadline == pytest.approx(80.0)


def test_next_maintenance_deadline_keepalive_without_reference() -> None:
    options = ConnectionOptions(settings_keepalive=True, status_interval=30)
    client = make_client(options)
    now = 100.0
    client._connected_monotonic = None
    client._last_status_request_monotonic = 50.0
    client._initial_settings_keepalive_pending = False
    client._settings = None
    client._settings_monotonic = None
    client._last_settings_keepalive_monotonic = None

    deadline = client._next_maintenance_deadline(now)

    assert deadline == pytest.approx(80.0)


@pytest.mark.asyncio
async def test_maintenance_loop_waits_until_computed_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=45,
        watchdog_timeout=120,
        settings_keepalive=False,
    )
    client = make_client(options)
    client._connected = True
    client._connected_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._last_status_request_monotonic = 100.0
    now = 110.0

    def loop_time() -> float:
        return now

    waits: list[float | None] = []

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    client._loop_time = loop_time  # type: ignore[method-assign]
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert waits == [pytest.approx(35.0)]


@pytest.mark.asyncio
async def test_wait_for_maintenance_wakeup_clears_event() -> None:
    class NeverStop:
        def is_set(self) -> bool:
            return False

        async def wait(self) -> None:
            await asyncio.sleep(10)

    client = make_client()
    client._stop_event = NeverStop()  # type: ignore[assignment]
    client._maintenance_wakeup.set()

    await client._wait_for_maintenance_wakeup(timeout=0.1)

    assert not client._maintenance_wakeup.is_set()


@pytest.mark.asyncio
async def test_wait_for_maintenance_wakeup_propagates_non_timeout_exception() -> None:
    class ErrorStop:
        def is_set(self) -> bool:
            return False

        async def wait(self) -> None:
            raise RuntimeError("boom")

    client = make_client()
    client._stop_event = ErrorStop()  # type: ignore[assignment]

    with pytest.raises(RuntimeError, match="boom"):
        await client._wait_for_maintenance_wakeup(timeout=0.1)


@pytest.mark.asyncio
async def test_apply_options_wakes_maintenance_scheduler() -> None:
    client = make_client()
    client._loop = asyncio.get_running_loop()
    client._maintenance_wakeup.clear()

    await client.async_apply_options(ConnectionOptions(status_interval=15))
    await asyncio.sleep(0)

    assert client._maintenance_wakeup.is_set()


@pytest.mark.asyncio
async def test_maintenance_transport_watchdog_uses_any_packet_clock(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    transport_expired = "Transport watchdog expired"
    telemetry_expired = "Telemetry watchdog expired"
    cases = (
        ("no_packet", (), transport_expired, 0, 1, 0),
        ("total_silence", (("status", 110.0),), transport_expired, 1, 1, 0),
        ("non_status_only", (("settings", 160.0),), telemetry_expired, 1, 0, 1),
        (
            "stale_status_recent_packet",
            (("status", 110.0), ("settings", 160.0)),
            telemetry_expired,
            2,
            0,
            1,
        ),
        (
            "invalid_after_last_packet",
            (("status", 110.0), ("invalid", 160.0)),
            transport_expired,
            1,
            1,
            0,
        ),
        ("fresh_status", (("status", 160.0),), None, 1, 0, 0),
        ("exact_timeout", (), None, 0, 0, 0),
    )

    for (
        name,
        notifications,
        expected_reason,
        valid_packets,
        transport,
        telemetry,
    ) in cases:
        options = ConnectionOptions(watchdog_timeout=50)
        client = make_client(options)
        fake = FakeClient()
        clock = [100.0]
        await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
        callback = fake.notification_callback
        assert callback is not None

        for kind, received_at in notifications:
            clock[0] = received_at
            frame = {
                "status": status_frame,
                "settings": settings_frame,
                "invalid": b"malformed notification",
            }[kind]
            callback(FakeCharacteristic(), bytearray(frame))

        assert client.snapshot().statistics.valid_packets == valid_packets, name
        clock[0] = 150.0 if name == "exact_timeout" else 161.0

        reasons: list[str] = []

        async def reconnect(
            reason: str, *, category: str = "manual", reasons: list[str] = reasons
        ) -> None:
            del category
            reasons.append(reason)

        monkeypatch.setattr(client, "async_reconnect", reconnect)
        client._last_status_request_monotonic = clock[0] - options.status_interval
        client._stop_event = IterationStop()  # type: ignore[assignment]
        writes_before_maintenance = len(fake.writes)
        await client._maintenance_loop()

        assert reasons == ([] if expected_reason is None else [expected_reason]), name
        expected_writes = (
            []
            if expected_reason is not None
            else [client_module.encode_status_request()]
        )
        assert fake.writes[writes_before_maintenance:] == expected_writes, name
        statistics = client.snapshot().statistics
        assert statistics.watchdog_resets == transport + telemetry, name
        assert statistics.transport_watchdog_resets == transport, name
        assert statistics.telemetry_watchdog_resets == telemetry, name


@pytest.mark.asyncio
async def test_watchdog_reconnect_disconnects_and_invalidates_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(ConnectionOptions(watchdog_timeout=50))
    fake = FakeClient()
    clock = [100.0]
    await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
    generation = client._active_session_generation
    assert generation is not None

    clock[0] = 151.0
    client._stop_event = IterationStop()  # type: ignore[assignment]
    await client._maintenance_loop()

    assert fake.disconnect_calls == 1
    assert not client._connected
    assert client._active_session_generation is None
    assert client.snapshot().statistics.watchdog_resets == 1

    client._stop_event = IterationStop()  # type: ignore[assignment]
    await client._maintenance_loop()

    assert client.snapshot().statistics.watchdog_resets == 1
    assert client.snapshot().statistics.transport_watchdog_resets == 1
    assert client.snapshot().statistics.telemetry_watchdog_resets == 0


@pytest.mark.asyncio
async def test_recovered_status_prevents_telemetry_watchdog_reconnect(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Any,
) -> None:
    options = ConnectionOptions(
        status_interval=10,
        stale_timeout=20,
        watchdog_timeout=30,
    )
    client = make_client(options)
    fake = FakeClient()
    fake.services = Services()
    now = [100.0]
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()
    assert fake.notification_callback is not None
    assert client.snapshot().connected
    status_request = client_module.encode_status_request()
    assert fake.writes == [status_request]

    reasons: list[str] = []

    async def reconnect(reason: str, *, category: str = "manual") -> None:
        del category
        reasons.append(reason)

    monkeypatch.setattr(client, "async_reconnect", reconnect)

    async def maintenance_at(timestamp: float) -> None:
        now[0] = timestamp
        client._stop_event = IterationStop()  # type: ignore[assignment]
        await client._maintenance_loop()

    await maintenance_at(110.0)
    await maintenance_at(120.0)
    assert fake.writes == [status_request] * 3

    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    first_status = bytes.fromhex("A5 65 B1 00 01 08 01 00 32 00 64 00 32 00 78 65")
    second_status = notification_builder(
        0x01,
        bytes((0x03, 62, 0, 155, 0, 44, 0, 90)),
    )
    split = len(second_status) // 2

    now[0] = 124.0
    fake.notification_callback(
        fake.services.notify,
        bytearray(invalid_prefix + first_status + second_status[:split]),
    )
    assert _runtime_status_battery_percentage(client) is None
    assert client.snapshot().statistics.valid_packets == 0

    now[0] = 124.9
    fake.notification_callback(fake.services.notify, bytearray(second_status[split:]))
    assert _runtime_status_battery_percentage(client) == 62
    assert client._status_version == 2
    assert client._status_monotonic == 124.9
    assert client.snapshot().statistics.valid_packets == 2
    assert client._session_status_notification_count == 2

    await maintenance_at(131.0)

    assert reasons == []
    snapshot = client.snapshot()
    assert snapshot.connected
    assert snapshot.status is not None
    assert snapshot.status.battery_percent == 62
    assert snapshot.status_monotonic == 124.9
    assert snapshot.statistics.watchdog_resets == 0
    assert snapshot.statistics.telemetry_watchdog_resets == 0
    assert fake.writes == [status_request] * 4
    assert all(frame == status_request for frame in fake.writes)


@pytest.mark.asyncio
async def test_maintenance_initial_and_periodic_settings_keepalive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(settings_keepalive=True)
    client = make_client(options)
    client._connected = True
    client._active_session_generation = 1
    client._connected_monotonic = monotonic()
    client._last_packet_monotonic = monotonic()
    client._last_status_request_monotonic = monotonic()
    client._settings = settings()
    client._settings_monotonic = monotonic()
    client._initial_settings_keepalive_pending = True
    client._stop_event = IterationStop()  # type: ignore[assignment]
    sends = 0

    async def send(
        *, expected_session_generation: int | None = None, automatic: bool = False
    ) -> None:
        nonlocal sends
        assert expected_session_generation == 1
        assert automatic
        sends += 1
        client._initial_settings_keepalive_pending = False
        client._last_settings_keepalive_monotonic = monotonic()
        client._last_settings_keepalive_attempt_monotonic = None

    monkeypatch.setattr(client, "async_send_settings_keepalive", send)
    await client._maintenance_loop()
    assert sends == 1

    client._stop_event = IterationStop()  # type: ignore[assignment]
    client._initial_settings_keepalive_pending = False
    client._last_settings_keepalive_monotonic = (
        monotonic() - options.settings_keepalive_interval - 1
    )
    await client._maintenance_loop()
    assert sends == 2

    client._stop_event = IterationStop()  # type: ignore[assignment]
    client._last_settings_keepalive_monotonic = (
        monotonic() - options.settings_keepalive_interval - 1
    )

    async def fail_send(
        *, expected_session_generation: int | None = None, automatic: bool = False
    ) -> None:
        assert expected_session_generation == 1
        assert automatic
        raise StateUnavailableError("stale")

    monkeypatch.setattr(client, "async_send_settings_keepalive", fail_send)
    await client._maintenance_loop()

    client._stop_event = IterationStop()  # type: ignore[assignment]
    client._last_settings_keepalive_monotonic = (
        monotonic() - options.settings_keepalive_interval - 1
    )
    client._last_settings_keepalive_attempt_monotonic = None

    async def fail_direct_send(*, automatic: bool = False) -> None:
        assert automatic
        raise NotConnectedError("offline")

    monkeypatch.setattr(client, "async_send_settings_keepalive", fail_direct_send)
    await client._maintenance_loop()


@pytest.mark.asyncio
async def test_maintenance_waits_without_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    client._connected = True
    client._connected_monotonic = monotonic()
    client._last_packet_monotonic = monotonic()
    client._last_status_request_monotonic = monotonic()
    waits: list[float | None] = []

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_next_maintenance_deadline", lambda now: None)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert waits == [None]


@pytest.mark.asyncio
async def test_sleep_fresh_device_and_freshness_notifications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(ConnectionOptions(stale_timeout=20, settings_stale_timeout=10))
    await client._sleep_until_retry(0.001)
    client._stop_event.set()
    await client._sleep_until_retry(1)

    sentinel = FakeDevice()
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda hass, address, connectable: sentinel,
    )
    assert _fresh_device_matches(client, sentinel)

    client._connected = True
    updates = Mock()
    client.set_update_callback(updates)
    transitions = (
        (100.0, 100.0, 100.0, 1),
        (111.0, 111.0, 100.0, 2),
        (112.0, 111.0, 112.0, 3),
        (132.0, 111.0, 132.0, 4),
    )
    for now, status_time, settings_time, expected_updates in transitions:
        client._status_monotonic = status_time
        client._settings_monotonic = settings_time
        for _ in range(2):
            client._emit_freshness_change(now)
            assert updates.call_count == expected_updates


@pytest.mark.asyncio
async def test_retry_wait_is_woken_when_a_route_reappears_or_changes() -> None:
    client = make_client()
    route = SimpleNamespace(
        address=client.address,
        details={"source": "proxy-a"},
    )
    selected_route: list[Any | None] = [route]
    client._device_provider = lambda address: selected_route[0]
    info = SimpleNamespace(name=client.advertised_name, rssi=-50)
    client.update_advertisement(info)
    generation = client._retry_route_generation
    client._advertisement_event.clear()

    wait = asyncio.create_task(
        client._wait_for_retry_trigger(
            after_generation=generation,
            timeout=1,
        )
    )
    await asyncio.sleep(0)

    for rssi in (-51, -52, -53):
        client.update_advertisement(
            SimpleNamespace(name=client.advertised_name, rssi=rssi)
        )
    assert client._retry_route_generation == generation
    assert not client._advertisement_event.is_set()

    selected_route[0] = None
    for rssi in (-54, -55, -56):
        client.update_advertisement(
            SimpleNamespace(name=client.advertised_name, rssi=rssi)
        )
    assert client._retry_route_generation == generation
    selected_route[0] = route
    client.update_advertisement(info)

    assert await wait is True
    assert client._retry_route_generation == generation + 1

    selected_route[0] = SimpleNamespace(
        address=client.address,
        details={"source": "proxy-b"},
    )
    client.update_advertisement(info)
    assert client._retry_route_generation == generation + 2


def test_retry_route_identity_handles_adapter_paths_and_address_fallback() -> None:
    client = make_client()
    address_device: Any = SimpleNamespace(address=client.address, details={})

    assert not observe_retry_route(
        client,
        address_device,
        allow_early_retry=False,
    )
    assert client._retry_route_key == ("address", client.address)
    assert client._retry_route_generation == 0

    path_device: Any = SimpleNamespace(
        address=client.address,
        details={
            "path": "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF",
            "source": "proxy-a",
        },
    )
    assert observe_retry_route(client, path_device, allow_early_retry=True)
    assert client._retry_route_key == (
        "path",
        "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF",
    )
    assert not observe_retry_route(client, path_device, allow_early_retry=True)
    assert client._retry_route_generation == 1


@pytest.mark.asyncio
async def test_retry_wait_handles_immediate_timeout_stop_and_clear_race() -> None:
    client = make_client()
    client._retry_route_generation = 2
    assert await client._wait_for_retry_trigger(
        after_generation=1,
        timeout=1,
    )

    assert not await client._wait_for_retry_trigger(
        after_generation=2,
        timeout=0,
    )
    assert not await client._wait_for_retry_trigger(
        after_generation=2,
        timeout=0.001,
    )

    stopped = make_client()
    stop_wait = asyncio.create_task(
        stopped._wait_for_retry_trigger(
            after_generation=0,
            timeout=1,
        )
    )
    await asyncio.sleep(0)
    stopped._stop_event.set()
    stopped._advertisement_event.set()
    assert await stop_wait is False

    raced = make_client()

    class AdvertisementOnClear:
        def clear(self) -> None:
            raced._retry_route_generation += 1

        async def wait(self) -> None:
            raise AssertionError("the generation check should avoid waiting")

        def set(self) -> None:
            return None

    raced._advertisement_event = AdvertisementOnClear()  # type: ignore[assignment]
    assert await raced._wait_for_retry_trigger(
        after_generation=0,
        timeout=1,
    )


@pytest.mark.asyncio
async def test_retry_wait_enforces_route_floor_after_jitter_expires() -> None:
    client = make_client()
    client._retry_not_before_monotonic = monotonic() + 0.04

    class RouteAppearsDuringClear:
        appeared = False

        def clear(self) -> None:
            if not self.appeared:
                self.appeared = True
                client._retry_route_generation += 1

        async def wait(self) -> None:
            await asyncio.Event().wait()

        def set(self) -> None:
            return None

    client._advertisement_event = RouteAppearsDuringClear()  # type: ignore[assignment]

    started = monotonic()
    assert await client._wait_for_retry_trigger(
        after_generation=0,
        timeout=0.005,
    )

    assert monotonic() - started >= 0.035


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("floor_delay", "fallback_delay", "minimum_elapsed"),
    [
        (0.02, 0.06, 0.05),
        (-0.01, 0.03, 0.025),
        (0.06, 0.01, 0.055),
    ],
    ids=["floor-before-fallback", "floor-already-elapsed", "fallback-before-floor"],
)
async def test_retry_wait_without_route_preserves_fallback_deadline(
    floor_delay: float,
    fallback_delay: float,
    minimum_elapsed: float,
) -> None:
    client = make_client()
    client._retry_not_before_monotonic = monotonic() + floor_delay

    started = monotonic()
    assert not await client._wait_for_retry_trigger(
        after_generation=0,
        timeout=fallback_delay,
    )
    elapsed = monotonic() - started

    assert elapsed >= minimum_elapsed
    assert elapsed < max(floor_delay, fallback_delay, 0.0) + 0.2


@pytest.mark.asyncio
async def test_retry_wait_allows_route_change_at_floor_before_long_fallback() -> None:
    client = make_client()
    client._retry_not_before_monotonic = monotonic() + 0.04

    async def change_route() -> None:
        await asyncio.sleep(0.005)
        client._retry_route_generation += 1
        client._advertisement_event.set()

    started = monotonic()
    route_change = asyncio.create_task(change_route())
    assert await client._wait_for_retry_trigger(
        after_generation=0,
        timeout=0.2,
    )
    elapsed = monotonic() - started
    await route_change

    assert elapsed >= 0.035
    assert elapsed < 0.15
