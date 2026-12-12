"""Connection-loop, maintenance, probing, and lifecycle tests."""

from __future__ import annotations

import asyncio
from time import monotonic
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import (
    AllpowersBLEClient,
    DeviceNotFoundError,
    UnsupportedDeviceError,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StateUnavailableError

from tests.ha_stubs import (
    FakeBleakError,
    FakeCharacteristic,
    FakeClient,
    FakeDevice,
)
from tests.helpers import FakeHass, settings, status


from tests._client_runtime.support import (
    Services,
    _emit_fake_notification,
    _emit_fake_callback,
    _fake_transport_is_connected,
    _pending_output_transaction_is_clear,
    _pending_settings_transaction_is_clear,
    _runtime_is_connected,
    _runtime_owns_transport,
    _settings_timestamp_is_missing,
    _set_client_transport,
    connect_fake,
    make_client,
)


class ControlledRetryEvent:
    """Advance a supplied monotonic clock when production retry wait clears."""

    def __init__(self, clock: list[float]) -> None:
        self._event = asyncio.Event()
        self._clock = clock
        self._loop = asyncio.get_running_loop()
        self.next_advance: float | None = None
        self.advance_plan: list[tuple[float, Any | None]] = []

    def clear(self) -> None:
        self._event.clear()
        if self.advance_plan:
            delay, callback = self.advance_plan.pop(0)
            self._loop.call_soon(self._advance, delay, callback)
        elif self.next_advance is not None:
            delay = self.next_advance
            self.next_advance = None
            self._loop.call_soon(self._advance, delay, None)

    def _advance(self, delay: float, callback: Any | None) -> None:
        self._clock[0] += delay
        if callback is not None:
            callback()
        self._event.set()

    def set(self) -> None:
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()


@pytest.mark.asyncio
async def test_expired_pending_transactions_require_fresh_updates(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    client = make_client()
    fake = connect_fake(client)
    now = monotonic()
    client._status = status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    client._status_monotonic = now
    client._status_version = 1
    client._pending_output_transaction = client_module.PendingOutputTransaction(
        session_generation=1,
        source_version=1,
        target_dc=True,
        target_ac=True,
        target_light=True,
        sent_monotonic=now - 10,
        confirm_deadline_monotonic=now - 1,
    )
    client._settings = settings(raw_flags=0xA0)
    client._settings_monotonic = now
    client._settings_version = 1
    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=1,
        target=settings(raw_flags=0xFF),
        sent_monotonic=now - 10,
        confirm_deadline_monotonic=now - 1,
    )
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)

    with pytest.raises(StateUnavailableError, match="timed out"):
        await client.async_set_ac(True)
    with pytest.raises(StateUnavailableError, match="timed out"):
        await client.async_set_eco(True)

    _emit_fake_notification(client, status_frame)
    _emit_fake_notification(client, settings_frame)

    await client.async_set_ac(False)
    await client.async_set_eco(False)

    assert len(fake.writes) == 2


@pytest.mark.asyncio
async def test_connection_loop_success_reconnect_and_error_boundaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    attempts = 0
    disconnects = 0

    async def connect() -> None:
        nonlocal attempts
        attempts += 1
        client._disconnect_event.set()
        if attempts == 2:
            client._stop_event.set()

    async def disconnect() -> None:
        nonlocal disconnects
        disconnects += 1

    async def no_wait(*, after_generation: int, timeout: float) -> bool:
        del after_generation, timeout
        return False

    monkeypatch.setattr(client, "_connect_once", connect)
    monkeypatch.setattr(client, "_disconnect_client", disconnect)
    monkeypatch.setattr(client, "_wait_for_retry_trigger", no_wait)
    await client._connection_loop()
    assert attempts == 2
    assert disconnects == 2
    assert client.snapshot().statistics.reconnects == 1

    another = make_client()

    async def fail_expected() -> None:
        another._stop_event.set()
        raise DeviceNotFoundError("missing")

    monkeypatch.setattr(another, "_connect_once", fail_expected)
    monkeypatch.setattr(another, "_disconnect_client", disconnect)
    await another._connection_loop()
    assert "DeviceNotFoundError" in (another.snapshot().last_error or "")

    unexpected = make_client()

    async def fail_unexpected() -> None:
        unexpected._stop_event.set()
        raise RuntimeError("boom")

    monkeypatch.setattr(unexpected, "_connect_once", fail_unexpected)
    monkeypatch.setattr(unexpected, "_disconnect_client", disconnect)
    with pytest.raises(RuntimeError, match="boom"):
        await unexpected._connection_loop()


@pytest.mark.asyncio
@pytest.mark.parametrize("advertisement_triggered", [False, True])
async def test_failed_connection_retry_trigger_controls_backoff(
    monkeypatch: pytest.MonkeyPatch,
    advertisement_triggered: bool,
) -> None:
    client = make_client(ConnectionOptions(reconnect_max_delay=10))
    attempts = 0
    waits: list[tuple[int, float]] = []

    async def fail() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 3:
            client._stop_event.set()
        raise DeviceNotFoundError("missing")

    async def disconnect() -> None:
        return None

    async def wait(*, after_generation: int, timeout: float) -> bool:
        waits.append((after_generation, timeout))
        return advertisement_triggered

    monkeypatch.setattr(client, "_connect_once", fail)
    monkeypatch.setattr(client, "_disconnect_client", disconnect)
    monkeypatch.setattr(client, "_wait_for_retry_trigger", wait)
    monkeypatch.setattr(client, "_retry_delay_with_jitter", lambda delay: delay)

    await client._connection_loop()

    assert attempts == 3
    assert waits == [(0, 1.0), (0, 2.0)]


@pytest.mark.asyncio
async def test_connection_loop_bounds_retries_under_repeated_same_route_ads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(ConnectionOptions(reconnect_max_delay=10))
    clock = [100.0]
    route: Any = SimpleNamespace(
        address=client.address,
        details={"source": "proxy-a"},
    )
    client._device_provider = lambda address: route
    client._loop_time = lambda: clock[0]  # type: ignore[method-assign]
    retry_event = ControlledRetryEvent(clock)
    client._advertisement_event = retry_event  # type: ignore[assignment]
    client.update_advertisement(SimpleNamespace(name=client.advertised_name, rssi=-50))
    retry_event._event.clear()

    attempt_times: list[float] = []
    requested_delays: list[float] = []
    attempts = 0

    def no_jitter(delay: float) -> float:
        requested_delays.append(delay)
        retry_event.next_advance = delay
        return delay

    async def transport_boundary(*args: Any, **kwargs: Any) -> FakeClient:
        nonlocal attempts
        del args, kwargs
        attempts += 1
        attempt_times.append(clock[0])
        clock[0] += 0.25
        if attempts == 4:
            connected = FakeClient()
            connected.services = Services()
            retry_event.next_advance = 1.0
            client._disconnect_event.set()
            return connected
        for rssi in (-51, -52, -53):
            client.update_advertisement(
                SimpleNamespace(name=client.advertised_name, rssi=rssi)
            )
        if attempts == 7:
            client._stop_event.set()
        raise DeviceNotFoundError("simulated connection failure")

    monkeypatch.setattr(client, "_retry_delay_with_jitter", no_jitter)
    monkeypatch.setattr(client, "_establish_connection", transport_boundary)

    await client._connection_loop()

    assert attempts == 7
    assert client.snapshot().statistics.successful_connections == 1
    assert requested_delays == [1.0, 2.0, 4.0, 1.0, 2.0]
    assert attempt_times == [
        100.0,
        101.25,
        103.5,
        107.75,
        109.0,
        110.25,
        112.5,
    ]
    assert client._advertisement_generation == 19
    assert client._retry_route_generation == 1


@pytest.mark.asyncio
async def test_connection_loop_bounds_alternating_routes_and_recovers_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(ConnectionOptions(reconnect_max_delay=10))
    clock = [100.0]
    routes: list[Any] = [
        SimpleNamespace(address=client.address, details={"source": "proxy-a"})
    ]
    client._device_provider = lambda address: routes[0]
    client._loop_time = lambda: clock[0]  # type: ignore[method-assign]
    retry_event = ControlledRetryEvent(clock)
    client._advertisement_event = retry_event  # type: ignore[assignment]
    client.update_advertisement(SimpleNamespace(name=client.advertised_name, rssi=-50))
    retry_event._event.clear()

    attempt_times: list[float] = []
    requested_delays: list[float] = []
    attempts = 0

    def change_route(source: str | None) -> None:
        routes[0] = (
            SimpleNamespace(address=client.address, details={"source": source})
            if source is not None
            else None
        )
        client.update_advertisement(
            SimpleNamespace(name=client.advertised_name, rssi=-50)
        )

    def no_jitter(delay: float) -> float:
        requested_delays.append(delay)
        if attempts in (1, 3, 4):
            current_source = (
                routes[0].details["source"] if routes[0] is not None else None
            )
            source = "proxy-a" if current_source == "proxy-b" else "proxy-b"
            if attempts == 1:
                retry_event.advance_plan.extend(
                    [
                        (0.1, lambda: change_route(None)),
                        (0.1, lambda: change_route(None)),
                        (0.2, lambda: change_route(source)),
                        (0.36, None),
                    ]
                )
            else:
                retry_event.advance_plan.extend(
                    [(0.25, lambda: change_route(source)), (0.5, None)]
                )
        return 0.6 if attempts == 1 else delay

    async def transport_boundary(*args: Any, **kwargs: Any) -> FakeClient:
        nonlocal attempts
        del args, kwargs
        attempts += 1
        attempt_times.append(clock[0])
        if attempts == 2:
            connected = FakeClient()
            connected.services = Services()
            retry_event.next_advance = 1.0
            client._disconnect_event.set()
            return connected

        clock[0] += 0.25
        if attempts == 5:
            client._stop_event.set()
        raise DeviceNotFoundError("simulated connection failure")

    monkeypatch.setattr(client, "_retry_delay_with_jitter", no_jitter)
    monkeypatch.setattr(client, "_establish_connection", transport_boundary)

    await client._connection_loop()

    assert attempt_times == pytest.approx([100.0, 101.01, 102.01, 103.01, 104.01])
    assert requested_delays == [1.0, 1.0, 2.0]
    assert client.snapshot().statistics.successful_connections == 1
    assert client._retry_route_generation >= 4


def test_retry_delay_with_jitter_is_bounded_and_seeded_per_client() -> None:
    options = ConnectionOptions(reconnect_max_delay=60)
    first = make_client(options)
    second = make_client(options)
    other = make_client(options, name="ALLPOWERS S700")
    other.address = "11:22:33:44:55:66"
    other._reconnect_jitter = client_module.Random(other.address).uniform

    base_delay = 40.0
    first_values = [first._retry_delay_with_jitter(base_delay) for _ in range(5)]
    second_values = [second._retry_delay_with_jitter(base_delay) for _ in range(5)]
    other_values = [other._retry_delay_with_jitter(base_delay) for _ in range(5)]

    assert first_values == second_values
    assert first_values != other_values
    assert all(0.0 <= value <= options.reconnect_max_delay for value in first_values)
    capped = first._retry_delay_with_jitter(120.0)
    assert 0.0 <= capped <= options.reconnect_max_delay


@pytest.mark.asyncio
async def test_connection_loop_propagates_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    entered = asyncio.Event()

    async def block() -> None:
        entered.set()
        await asyncio.Event().wait()

    async def disconnect() -> None:
        return None

    monkeypatch.setattr(client, "_connect_once", block)
    monkeypatch.setattr(client, "_disconnect_client", disconnect)
    task = asyncio.create_task(client._connection_loop())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_connection_loop_exits_immediately_when_stop_already_set() -> None:
    client = make_client()
    client._stop_event.set()

    await client._connection_loop()

    assert client.snapshot().statistics.connection_attempts == 0


@pytest.mark.asyncio
async def test_connect_once_success_missing_route_and_unsupported_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = FakeClient()
    fake.services = Services()
    captured: dict[str, Any] = {}

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        captured.update(kwargs)
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()
    assert client.snapshot().connected
    assert fake.notification_callback is not None
    assert fake.writes[-1] == client_module.encode_status_request()
    callback = captured["ble_device_callback"]
    assert callable(callback)
    assert isinstance(callback(), FakeDevice)
    assert captured["max_attempts"] == client_module.CONNECTION_ATTEMPTS == 1
    assert client.snapshot().statistics.successful_connections == 1

    missing = make_client()
    monkeypatch.setattr(missing, "_fresh_ble_device", lambda: None)
    with pytest.raises(DeviceNotFoundError):
        await missing._connect_once()

    unsupported = make_client(name="AP S700")
    monkeypatch.setattr(unsupported, "_fresh_ble_device", lambda: FakeDevice())
    with pytest.raises(UnsupportedDeviceError):
        await unsupported._connect_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("notify_properties", "write_properties", "response"),
    [
        (("notify",), ("write",), True),
        (("indicate",), ("write-without-response",), False),
        (("notify", "indicate"), ("write", "write-without-response"), True),
    ],
)
async def test_connection_initial_status_uses_discovered_write_mode(
    monkeypatch: pytest.MonkeyPatch,
    notify_properties: tuple[str, ...],
    write_properties: tuple[str, ...],
    response: bool,
) -> None:
    client = make_client()
    fake = FakeClient()
    fake.services = Services(
        notify_properties=notify_properties,
        write_properties=write_properties,
    )

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    await client._connect_once()

    assert fake.notification_callback is not None
    assert fake.writes == [client_module.encode_status_request()]
    assert fake.write_responses == [response]
    await client._disconnect_client()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "properties"),
    [
        ("notify", ()),
        ("notify", ("read",)),
        ("write", ()),
        ("write", ("read",)),
    ],
)
async def test_connection_rejects_invalid_gatt_properties_before_io(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    properties: tuple[str, ...],
) -> None:
    client = make_client()
    fake = FakeClient()
    fake.services = Services()
    getattr(fake.services, kind).properties = list(properties)

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    try:
        with pytest.raises(
            UnsupportedDeviceError, match=f"fff{1 if kind == 'notify' else 2}"
        ):
            await client._connect_once()
    finally:
        assert fake.notification_callback is None, (
            "invalid GATT properties reached notification setup"
        )
        assert fake.writes == [], "invalid GATT properties reached GATT write"

    assert fake.notification_callback is None
    assert fake.writes == []
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
async def test_reconnect_reselects_gatt_write_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    first = FakeClient()
    first.services = Services(write_properties=("write-without-response",))
    second = FakeClient()
    second.services = Services(write_properties=("write",))
    clients = iter((first, second))

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return next(clients)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    for fake, response in ((first, False), (second, True)):
        await client._connect_once()
        assert fake.write_responses == [response]
        await client._disconnect_client()

    assert first.disconnect_calls == second.disconnect_calls == 1


@pytest.mark.asyncio
async def test_notifications_during_start_notify_persist_identity_once_and_restore(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Any,
) -> None:
    name_frame = notification_builder(0x35, b"AP R600 V2.0")
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))

    class EarlyNotifyClient(FakeClient):
        async def start_notify(
            self,
            characteristic: object,
            callback: Any,
        ) -> None:
            await super().start_notify(characteristic, callback)
            callback(characteristic, bytearray(name_frame))
            callback(characteristic, bytearray(settings_frame))

    client = make_client(name="ALLPOWERS power station")
    client._device_identity = ""
    persisted: list[str] = []
    client._model_identity_callback = persisted.append
    fake = EarlyNotifyClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> EarlyNotifyClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()

    assert persisted == ["R600"]
    assert client.snapshot().model_identity == "R600"

    restarted = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS power station",
        device_identity=persisted[0],
        options=ConnectionOptions(),
    )
    restarted._settings = settings()
    restarted._connected = True
    restarted.update_advertisement(SimpleNamespace(name="aa:bb:cc:dd:ee:ff", rssi=-54))

    assert restarted.snapshot().model_identity == "R600"
    assert not restarted._runtime_model_support().capabilities.write_output_controls


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["AP S500", "AP S700"])
async def test_conflicted_rejected_identity_reconnects_read_only(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    client = make_client(name=name)
    client._identity_conflicted = True
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    await client._connect_once()

    assert client.snapshot().connected
    assert client._runtime_model_support().classification == "identity_conflict"
    assert not client._runtime_model_support().capabilities.write_output_controls


@pytest.mark.asyncio
async def test_generic_identity_with_persisted_conflict_can_reconnect_read_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(name="ALLPOWERS power station")
    client._device_identity = ""
    client._identity_conflicted = True
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    await client._connect_once()

    assert client.snapshot().connected
    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected_identity", ["AP S500", "AP S700"])
async def test_rejected_persisted_identity_recovers_after_current_session_settings(
    rejected_identity: str,
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Any,
) -> None:
    persisted: dict[str, Any] = {"identity": rejected_identity, "conflict": True}
    client = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS power station",
        device_identity=persisted["identity"],
        identity_conflicted=persisted["conflict"],
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
        options=ConnectionOptions(),
    )
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()

    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls
    assert not client._runtime_model_support().capabilities.write_settings_controls
    assert fake.writes == [client_module.encode_status_request()]

    client.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-55))
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    assert fake.notification_callback is not None
    fake.notification_callback(FakeCharacteristic(), bytearray(settings_frame))

    assert persisted == {"identity": "R600", "conflict": False}
    assert client._runtime_model_support().capabilities.write_output_controls
    assert client._runtime_model_support().capabilities.write_settings_controls

    restarted = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS power station",
        device_identity=persisted["identity"],
        identity_conflicted=persisted["conflict"],
        options=ConnectionOptions(),
    )
    restarted._connected = True
    restarted._settings = settings()
    restarted.update_advertisement(SimpleNamespace(name="aa:bb:cc:dd:ee:ff", rssi=-54))

    assert restarted.snapshot().model_identity == "R600"
    assert not restarted._runtime_model_support().capabilities.write_output_controls

    _emit_fake_notification(restarted, settings_frame)
    assert restarted._runtime_model_support().capabilities.write_output_controls


@pytest.mark.asyncio
async def test_reconnect_requires_current_session_settings_for_write_capability(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Any,
) -> None:
    client = make_client()
    client._settings_monotonic = monotonic()
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()

    assert client._settings is not None
    assert _settings_timestamp_is_missing(client)
    status_frame = notification_builder(0x01, bytes((0x10, 50, 0, 100, 0, 25, 0, 90)))
    _emit_fake_callback(fake, status_frame)
    output_write_capability = (
        client._runtime_model_support().capabilities.write_output_controls
    )
    try:
        with pytest.raises(StateUnavailableError):
            await client.async_set_ac(True)
    finally:
        if len(fake.writes) > 1:
            await client.async_stop()
        assert fake.writes == [client_module.encode_status_request()], (
            "stale prior-session settings authorized an output GATT write"
        )
    assert not output_write_capability
    assert fake.writes == [client_module.encode_status_request()]

    settings_notification = notification_builder(
        0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11))
    )
    _emit_fake_callback(fake, settings_notification)
    assert client._runtime_model_support().capabilities.write_output_controls


@pytest.mark.asyncio
async def test_early_status_waits_for_live_session_without_retry_churn(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    """Keep valid telemetry delivered during start_notify until the session is live."""
    import custom_components.allpowers_ble.device_client.supervision as supervision

    client = make_client()
    fake = FakeClient()
    fake.services = Services()
    notify_started = asyncio.Event()
    release_notify = asyncio.Event()
    waiter_rechecks = 0
    original_wait = asyncio.wait

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    async def gated_start_notify(characteristic: object, callback: Any) -> None:
        del characteristic
        fake.notification_callback = callback
        _emit_fake_callback(fake, status_frame)
        notify_started.set()
        await release_notify.wait()

    async def observed_wait(*args: Any, **kwargs: Any) -> Any:
        nonlocal waiter_rechecks
        waiter_rechecks += 1
        return await original_wait(*args, **kwargs)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(fake, "start_notify", gated_start_notify)
    monkeypatch.setattr(supervision.asyncio, "wait", observed_wait)
    wait_task = asyncio.create_task(client.async_wait_ready(0.5))
    connect_task = asyncio.create_task(client._connect_once())
    try:
        await asyncio.wait_for(notify_started.wait(), timeout=0.2)
        await asyncio.sleep(0.02)
        assert not wait_task.done()
        assert client._ready_event.is_set()
        assert not _runtime_is_connected(client)
        assert waiter_rechecks == 2

        release_notify.set()
        await asyncio.wait_for(connect_task, timeout=0.3)
        await asyncio.wait_for(wait_task, timeout=0.3)
        assert _runtime_is_connected(client)
        assert client._status_monotonic is not None
        assert waiter_rechecks == 2
    finally:
        release_notify.set()
        for task in (connect_task, wait_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(connect_task, wait_task, return_exceptions=True)
        await client.async_stop()


@pytest.mark.asyncio
async def test_connect_once_disconnects_when_gatt_validation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = FakeClient()
    fake.services = Services(service=False)

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    with pytest.raises(UnsupportedDeviceError):
        await client._connect_once()
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
async def test_disconnect_failure_retains_transport_ownership() -> None:
    class ErrorDisconnectClient(FakeClient):
        failures_remaining = 1

        async def disconnect(self) -> None:
            if self.failures_remaining:
                self.failures_remaining -= 1
                raise FakeBleakError("disconnect failed")
            await super().disconnect()

    client = make_client()
    fake = ErrorDisconnectClient()
    connect_fake(client, fake)
    client._connected = True
    client._active_session_generation = 1
    client._ready_event.set()
    client._pending_output_transaction = client_module.PendingOutputTransaction(
        session_generation=1,
        source_version=1,
        target_dc=True,
        target_ac=True,
        target_light=True,
        sent_monotonic=monotonic(),
        confirm_deadline_monotonic=monotonic() + 10,
    )
    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=1,
        target=settings(),
        sent_monotonic=monotonic(),
        confirm_deadline_monotonic=monotonic() + 10,
    )
    refresh = asyncio.create_task(asyncio.sleep(100))
    client._refresh_task = refresh

    with pytest.raises(FakeBleakError, match="disconnect failed"):
        await client._disconnect_client()

    assert refresh.cancelled() or refresh.cancelling()
    assert _runtime_owns_transport(client, fake)
    assert _fake_transport_is_connected(fake)
    assert not _runtime_is_connected(client)
    assert not client._ready_event.is_set()
    assert _pending_output_transaction_is_clear(client)
    assert _pending_settings_transaction_is_clear(client)
    fake.is_connected = False
    await client._disconnect_client()
    assert client._client is None


@pytest.mark.asyncio
async def test_disconnect_that_returns_while_connected_retains_ownership(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = connect_fake(client)

    async def remain_connected() -> None:
        fake.disconnect_calls += 1

    monkeypatch.setattr(fake, "disconnect", remain_connected)

    with pytest.raises(RuntimeError, match="remained connected"):
        await client._disconnect_client()

    assert fake.disconnect_calls == 1
    assert _fake_transport_is_connected(fake)
    assert _runtime_owns_transport(client, fake)
    assert not _runtime_is_connected(client)


@pytest.mark.asyncio
async def test_disconnect_does_not_clear_replacement_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = connect_fake(client)
    replacement = FakeClient()
    replacement.is_connected = False

    async def replace_owner_during_disconnect() -> None:
        fake.disconnect_calls += 1
        fake.is_connected = False
        _set_client_transport(client, replacement)

    monkeypatch.setattr(fake, "disconnect", replace_owner_during_disconnect)

    await client._disconnect_client()

    assert fake.disconnect_calls == 1
    assert client._client is replacement


@pytest.mark.asyncio
async def test_failed_runtime_status_request_clears_its_recovery_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    client._active_session_generation = 1

    async def fail_request(**kwargs: Any) -> None:
        del kwargs
        raise RuntimeError("injected status request failure")

    monkeypatch.setattr(client, "async_request_status", fail_request)

    with pytest.raises(RuntimeError, match="injected status request failure"):
        await client._request_maintenance_status(expected_session_generation=1)

    assert client._runtime_status_poll_id is None
    assert client._runtime_status_poll_response_id is None


@pytest.mark.asyncio
async def test_connect_cancellation_before_client_registration_disconnects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connected, unpublished client must be released on lock cancellation."""
    client = make_client()
    fake = FakeClient()
    fake.services = Services()
    established = asyncio.Event()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        established.set()
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    async with client._operation_lock:
        task = asyncio.create_task(client._connect_once())
        await established.wait()
        assert client._client is None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert client._client is None
    await client._disconnect_client()
    assert client._active_session_generation is None
    assert fake.disconnect_calls == 1
