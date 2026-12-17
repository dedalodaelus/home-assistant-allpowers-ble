"""Runtime GATT initialization timeout and readiness regressions."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client import setup as runtime_setup
from custom_components.allpowers_ble.device_client.observer import ClientObserver
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests._support.bleak_types import (
    require_bleak_characteristic,
    require_bleak_client,
)
from tests._support.client_state import (
    active_session_generation,
    assert_client_telemetry_present,
    assert_client_transport_released,
    assert_fake_transport_disconnected,
    assert_no_active_session_generation,
)
from tests.ha_stubs import FakeBleakError, FakeCharacteristic, FakeClient, FakeDevice
from tests._client_runtime.support import Services
from tests.helpers import FakeHass, settings


def test_services_instances_have_independent_gatt_state() -> None:
    first = Services()
    second = Services()

    first.service = False
    first.characteristics = False

    assert first.get_service(client_module.SERVICE_UUID) is None
    assert first.get_characteristic(client_module.NOTIFY_UUID) is None
    assert second.get_service(client_module.SERVICE_UUID) is second.required_service
    assert second.get_characteristic(client_module.NOTIFY_UUID) is second.notify
    assert second.notify is not first.notify


def make_client() -> AllpowersBLEClient:
    """Build a production client with the fast Home Assistant test stubs."""
    client = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="00:11:22:33:44:55",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    client._settings = settings()
    return client


@pytest.mark.asyncio
async def test_runtime_write_failure_after_session_revocation_does_not_publish() -> (
    None
):
    client = make_client()
    fake = FakeClient()
    client._client = require_bleak_client(fake)
    client._write_characteristic = require_bleak_characteristic(FakeCharacteristic())
    client._connected = True
    client._active_session_generation = 1
    updates = 0

    def on_update() -> None:
        nonlocal updates
        updates += 1

    client.set_update_callback(on_update)

    async def write_and_revoke(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        client._active_session_generation = None
        raise FakeBleakError("late revoked-session failure")

    fake.write_gatt_char = write_and_revoke  # type: ignore[method-assign]

    with pytest.raises(FakeBleakError, match="late revoked-session failure"):
        await client._write_frame_unlocked(b"test")

    assert client.snapshot().statistics.write_errors == 1
    assert client.snapshot().last_error is None
    assert not client._disconnect_event.is_set()
    assert updates == 0


@pytest.mark.asyncio
async def test_revoked_setup_cannot_clear_previous_connection_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A late successful write cannot turn a revoked setup into route recovery."""
    client = make_client()
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: None)
    with pytest.raises(client_module.DeviceNotFoundError):
        await client._connect_once()
    failure = client.snapshot().connection_failure
    assert failure is not None and failure.reason == "no_route"

    class RevokedSetupClient(FakeClient):
        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            await super().write_gatt_char(characteristic, data, response=response)
            client._invalidate_runtime_session()

    fake = RevokedSetupClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> RevokedSetupClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    try:
        with pytest.raises(client_module.NotConnectedError, match="session changed"):
            await client._connect_once()
        assert fake.writes == [client_module.encode_status_request()]
        assert_no_active_session_generation(client)
        assert client.snapshot().connection_failure == failure
    finally:
        await client._disconnect_client()


@pytest.mark.asyncio
async def test_setup_deadline_expiring_at_exit_is_a_completed_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expiry after the final write check must not look like route recovery."""
    client = make_client()
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: None)
    with pytest.raises(client_module.DeviceNotFoundError):
        await client._connect_once()
    first_failure = client.snapshot().connection_failure
    assert first_failure is not None and first_failure.reason == "no_route"

    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    wake_maintenance = client._wake_maintenance_loop

    def advance_past_deadline() -> None:
        deadline = client._runtime_setup_deadline
        if deadline is not None and deadline.active and not deadline.expired:
            assert fake.writes == [client_module.encode_status_request()]
            deadline._deadline = asyncio.get_running_loop().time() - 1
        wake_maintenance()

    connect_once = client._connect_once
    timeouts: list[TimeoutError] = []
    last_published = client.snapshot()

    async def observe_attempt_result() -> None:
        try:
            await connect_once()
        except TimeoutError as error:
            timeouts.append(error)
            raise

    async def finish_after_retry_boundary(**_kwargs: Any) -> bool:
        client._stop_event.set()
        return False

    def observe_update() -> None:
        nonlocal last_published
        last_published = client.snapshot()
        if last_published.last_error == "TimeoutError: initial_status_request":
            # Let the old implementation reach the retry boundary even if it
            # mistakenly enters the "connected, wait for disconnect" branch.
            client._disconnect_event.set()

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_wake_maintenance_loop", advance_past_deadline)
    monkeypatch.setattr(client, "_connect_once", observe_attempt_result)
    monkeypatch.setattr(client, "_wait_for_retry_trigger", finish_after_retry_boundary)
    client.set_update_callback(observe_update)
    async with asyncio.timeout(2):
        await client._connection_loop()

    assert [str(error) for error in timeouts] == ["GATT setup deadline expired"]
    assert fake.disconnect_calls == 1
    assert_fake_transport_disconnected(fake)
    assert_client_transport_released(client)
    assert_no_active_session_generation(client)
    snapshot = client.snapshot()
    assert not snapshot.connected
    assert snapshot.last_error == "TimeoutError: initial_status_request"
    failure = snapshot.connection_failure
    assert failure is not None
    assert failure.reason == "other"
    assert failure.generation > first_failure.generation
    assert last_published.connection_failure == failure


@pytest.mark.asyncio
async def test_runtime_setup_deadline_clock_guard_expires_before_timer_callback() -> (
    None
):
    """The absolute deadline guard is idempotent while its timer is pending."""
    expired: list[None] = []
    deadline = runtime_setup.RuntimeSetupDeadline(lambda: expired.append(None))

    async with deadline:
        deadline._deadline = asyncio.get_running_loop().time() - 1
        assert not deadline._timeout.expired()
        assert not deadline._deadline_handle.cancelled()

        with pytest.raises(TimeoutError, match="deadline expired"):
            deadline.check()
        with pytest.raises(TimeoutError, match="deadline expired"):
            deadline.check()

        assert expired == [None]
        assert deadline._deadline_handle.cancelled()

    assert not deadline.active
    assert expired == [None]


@pytest.mark.asyncio
async def test_runtime_notification_clock_guard_rejects_late_telemetry(
    status_frame: bytes,
) -> None:
    """A late notification cannot publish state before the timer callback runs."""
    client = make_client()
    fake = FakeClient()
    generation = client._activate_session_generation()
    client._client = require_bleak_client(fake)
    client._connected = True
    expired: list[None] = []

    def expire() -> None:
        expired.append(None)
        client._invalidate_runtime_session()

    deadline = runtime_setup.RuntimeSetupDeadline(expire)

    async with deadline:
        handler = client._make_notification_handler(
            generation, require_bleak_client(fake), deadline
        )
        deadline._deadline = asyncio.get_running_loop().time() - 1

        handler(
            require_bleak_characteristic(FakeCharacteristic()), bytearray(status_frame)
        )

        assert expired == [None]
        assert not client.snapshot().connected
        assert client._status_monotonic is None
        assert client._status is None


@pytest.mark.asyncio
async def test_runtime_setup_deadline_cleans_up_stalled_notification_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A blocked StartNotify is timed out and its published client is released."""
    client = make_client()
    observer = Mock(spec=ClientObserver)
    client.attach_observer(observer)
    notify_entered = asyncio.Event()

    class StalledNotifyClient(FakeClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            del characteristic, callback
            notify_entered.set()
            await asyncio.Event().wait()

    fake = StalledNotifyClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> StalledNotifyClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(runtime_setup, "RUNTIME_GATT_SETUP_TIMEOUT", 0.01)

    with pytest.raises(TimeoutError):
        await client._connect_once()

    assert notify_entered.is_set()
    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert fake.writes == []
    assert client._client is None
    assert client._active_session_generation is None
    assert not client.snapshot().connected
    observer.connection.assert_any_call(
        "connect_failed",
        1,
        stage="notification_subscription",
        error_type="TimeoutError",
    )


@pytest.mark.asyncio
async def test_runtime_setup_deadline_bounds_operation_lock_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connection obtained while teardown owns the lock is not published late."""
    client = make_client()
    observer = Mock(spec=ClientObserver)
    client.attach_observer(observer)
    established = asyncio.Event()
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        established.set()
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(runtime_setup, "RUNTIME_GATT_SETUP_TIMEOUT", 0.01)

    async with client._operation_lock:
        setup = asyncio.create_task(client._connect_once())
        await established.wait()
        with pytest.raises(TimeoutError):
            await setup

    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert fake.writes == []
    assert client._client is None
    assert client._active_session_generation is None
    assert client.snapshot().last_error == "TimeoutError: operation_lock"
    observer.connection.assert_any_call(
        "connect_failed",
        1,
        stage="operation_lock",
        error_type="TimeoutError",
    )


@pytest.mark.asyncio
async def test_runtime_initial_status_write_timeout_reports_its_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The existing write bound cleans up a blocked initial status request."""
    client = make_client()
    observer = Mock(spec=ClientObserver)
    client.attach_observer(observer)
    write_entered = asyncio.Event()

    class StalledWriteClient(FakeClient):
        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            del characteristic, data, response
            write_entered.set()
            await asyncio.Event().wait()

    fake = StalledWriteClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> StalledWriteClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)

    with pytest.raises(TimeoutError):
        await client._connect_once()

    assert write_entered.is_set()
    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert client._active_session_generation is None
    assert not client.snapshot().connected
    observer.connection.assert_any_call(
        "connect_failed",
        1,
        stage="initial_status_request",
        error_type="TimeoutError",
    )


@pytest.mark.asyncio
async def test_runtime_setup_uses_one_budget_across_subscription_and_initial_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two stages shorter than the budget still exceed its single deadline."""
    client = make_client()
    notify_returned = asyncio.Event()
    write_entered = asyncio.Event()
    write_returned = asyncio.Event()

    class CombinedDelayClient(FakeClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            await super().start_notify(characteristic, callback)
            await asyncio.sleep(0.6)
            notify_returned.set()

        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            del characteristic, data, response
            write_entered.set()
            await asyncio.sleep(0.55)
            write_returned.set()

    fake = CombinedDelayClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> CombinedDelayClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(runtime_setup, "RUNTIME_GATT_SETUP_TIMEOUT", 1.0)
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 1.0)

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(client._connect_once(), timeout=2.0)

    assert notify_returned.is_set()
    assert write_entered.is_set()
    assert not write_returned.is_set()
    assert fake.writes == []
    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert client.snapshot().last_error == "TimeoutError: initial_status_request"
    assert not client.snapshot().connected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("late_error", "clock_overdue"),
    [
        (None, False),
        ("SENTINEL_LATE_BACKEND_ERROR", False),
        ("SENTINEL_CLOCK_OVERDUE_ERROR", True),
    ],
    ids=["late-return", "late-bleak-error", "clock-overdue-before-timer"],
)
async def test_runtime_late_initial_write_cannot_restore_expired_session(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
    caplog: pytest.LogCaptureFixture,
    late_error: str | None,
    clock_overdue: bool,
) -> None:
    """Late write completion or failure cannot replace the expired setup state."""
    client = make_client()
    observer = Mock(spec=ClientObserver)
    client.attach_observer(observer)
    monkeypatch.setattr(
        runtime_setup, "RUNTIME_GATT_SETUP_TIMEOUT", 1.0 if clock_overdue else 0.05
    )
    original_deadline = client_module.RuntimeSetupDeadline
    deadlines: list[runtime_setup.RuntimeSetupDeadline] = []

    def make_deadline(*args: Any, **kwargs: Any) -> runtime_setup.RuntimeSetupDeadline:
        deadline = original_deadline(*args, **kwargs)
        deadlines.append(deadline)
        return deadline

    monkeypatch.setattr(client_module, "RuntimeSetupDeadline", make_deadline)
    write_entered = asyncio.Event()
    cancellation_caught = asyncio.Event()
    allow_late_return = asyncio.Event()
    expiry_published = asyncio.Event()
    published_updates = []
    expiry_index: int | None = None

    def on_update() -> None:
        nonlocal expiry_index
        snapshot = client.snapshot()
        published_updates.append(snapshot)
        if (
            not snapshot.connected
            and snapshot.last_error == "TimeoutError: initial_status_request"
        ):
            if expiry_index is None:
                expiry_index = len(published_updates) - 1
            expiry_published.set()

    client.set_update_callback(on_update)

    class CancellationResistantWriteClient(FakeClient):
        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            del characteristic, data, response
            write_entered.set()
            try:
                if clock_overdue:
                    await allow_late_return.wait()
                else:
                    await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancellation_caught.set()
                await allow_late_return.wait()
            if late_error is not None:
                raise FakeBleakError(late_error)

    fake = CancellationResistantWriteClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> CancellationResistantWriteClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    with caplog.at_level(logging.DEBUG):
        setup = asyncio.create_task(client._connect_once())
        try:
            await asyncio.wait_for(write_entered.wait(), timeout=1.0)
            callback = fake.notification_callback
            assert callback is not None

            callback(FakeCharacteristic(), bytearray(status_frame))
            callback(FakeCharacteristic(), bytearray(settings_frame))
            assert client.snapshot().connected
            assert client._ready_event.is_set()
            assert all(
                value is not None
                for value in (client._status_monotonic, client._settings_monotonic)
            )
            assert any(
                snapshot.connected
                and snapshot.status_monotonic is not None
                and snapshot.settings_monotonic is not None
                for snapshot in published_updates
            )

            if clock_overdue:
                deadline = deadlines[0]
                deadline._deadline = asyncio.get_running_loop().time() - 0.001
                assert not deadline.expired
                assert not deadline._timeout.expired()
                assert not deadline._deadline_handle.cancelled()
                assert (
                    deadline._deadline_handle.when() > asyncio.get_running_loop().time()
                )
                allow_late_return.set()
                await asyncio.wait_for(expiry_published.wait(), timeout=1.0)
                assert fake.is_connected
                assert fake.disconnect_calls == 0
                assert not client.snapshot().connected
                assert not client._ready_event.is_set()
                assert fake.writes == []
            else:
                await asyncio.wait_for(cancellation_caught.wait(), timeout=1.0)
                await asyncio.wait_for(expiry_published.wait(), timeout=1.0)
                assert not setup.done()
                assert fake.is_connected
                assert fake.disconnect_calls == 0
                assert client._client is require_bleak_client(fake)
                assert_no_active_session_generation(client)
                assert not client.snapshot().connected
                assert not client._ready_event.is_set()
                assert client._status_monotonic is None
                assert client._settings_monotonic is None
                assert fake.writes == []

                expiry_snapshot = published_updates[-1]
                assert not expiry_snapshot.connected
                assert expiry_snapshot.status_monotonic is None
                assert expiry_snapshot.settings_monotonic is None
                allow_late_return.set()

            with pytest.raises(TimeoutError):
                await asyncio.wait_for(setup, timeout=1.0)

            assert fake.disconnect_calls == 1
            assert_fake_transport_disconnected(fake)
            assert_client_transport_released(client)
            assert (
                client.snapshot().last_error == "TimeoutError: initial_status_request"
            )
            assert not client._ready_event.is_set()
            post_expiry_updates = published_updates[expiry_index:]
            assert post_expiry_updates
            assert all(
                not snapshot.connected
                and snapshot.last_error == "TimeoutError: initial_status_request"
                and snapshot.status_monotonic is None
                and snapshot.settings_monotonic is None
                for snapshot in post_expiry_updates
            )
            assert expiry_index is not None
            assert all(
                late_error not in repr(snapshot)
                for snapshot in published_updates
                if late_error is not None
            )
            observer.connection.assert_any_call(
                "connect_failed",
                1,
                stage="initial_status_request",
                error_type="TimeoutError",
            )
            observer.connection.assert_any_call(
                "disconnected", 1, stage="write_failure"
            )
            assert (
                sum(
                    call.args[0] == "connect_failed"
                    for call in observer.connection.call_args_list
                )
                == 1
            )
            assert (
                sum(
                    "Runtime connection failed during initial_status_request"
                    in record.message
                    for record in caplog.records
                )
                == 1
            )
        finally:
            allow_late_return.set()
            if not setup.done():
                setup.cancel()
                await asyncio.gather(setup, return_exceptions=True)


@pytest.mark.asyncio
async def test_runtime_late_subscription_cannot_restore_authority_and_retries(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    """Late setup is revoked, cleaned up, and retried on a fresh transport."""
    client = make_client()
    monkeypatch.setattr(runtime_setup, "RUNTIME_GATT_SETUP_TIMEOUT", 0.05)
    monkeypatch.setattr(client, "_retry_delay_with_jitter", lambda delay: 0.0)
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)

    notify_entered = asyncio.Event()
    cancellation_caught = asyncio.Event()
    allow_late_return = asyncio.Event()
    first_disconnected = asyncio.Event()

    class CancellationResistantClient(FakeClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            await super().start_notify(characteristic, callback)
            notify_entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancellation_caught.set()
                await allow_late_return.wait()

        async def disconnect(self) -> None:
            await super().disconnect()
            first_disconnected.set()

    class ReadyClient(FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.status_received = asyncio.Event()

        async def start_notify(self, characteristic: object, callback: Any) -> None:
            await super().start_notify(characteristic, callback)
            callback(FakeCharacteristic(), bytearray(settings_frame))

        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            await super().write_gatt_char(characteristic, data, response=response)
            if data == client_module.encode_status_request():
                assert self.notification_callback is not None
                self.notification_callback(
                    FakeCharacteristic(), bytearray(status_frame)
                )
                self.status_received.set()

    first = CancellationResistantClient()
    recovered = ReadyClient()
    first.services = Services()
    recovered.services = Services()
    transports = iter((first, recovered))
    establish_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        nonlocal establish_calls
        del args, kwargs
        establish_calls += 1
        return next(transports)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    try:
        await client.async_start()
        await asyncio.wait_for(notify_entered.wait(), timeout=1.0)
        await asyncio.wait_for(cancellation_caught.wait(), timeout=1.0)

        old_callback = first.notification_callback
        assert old_callback is not None
        assert client._client is require_bleak_client(first)
        assert_no_active_session_generation(client)
        assert not client.snapshot().connected
        assert not client._ready_event.is_set()
        assert first.disconnect_calls == 0
        assert establish_calls == 1

        writer_entered = asyncio.Event()

        async def queued_writer() -> None:
            writer_entered.set()
            await client.async_request_status()

        writer = asyncio.create_task(queued_writer())
        await writer_entered.wait()
        await asyncio.sleep(0)
        assert not writer.done()

        status_before_stale_callback = client.snapshot().status
        old_status = notification_builder(
            0x01,
            bytes((0x13, 88, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
        )
        old_callback(FakeCharacteristic(), bytearray(old_status))
        old_callback(FakeCharacteristic(), bytearray(settings_frame))
        assert client.snapshot().status == status_before_stale_callback
        assert client._status_monotonic is None
        assert client._settings_monotonic is None
        assert first.writes == []

        allow_late_return.set()
        await asyncio.wait_for(first_disconnected.wait(), timeout=1.0)
        await asyncio.wait_for(recovered.status_received.wait(), timeout=1.0)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1.0)

        with pytest.raises(client_module.NotConnectedError):
            await asyncio.wait_for(writer, timeout=1.0)

        recovered_generation = active_session_generation(client)
        assert recovered_generation is not None
        assert recovered_generation > 1
        assert establish_calls == 2
        assert first.disconnect_calls == 1
        assert not first.is_connected
        assert_client_telemetry_present(client)

        status_version = client._status_version
        old_callback(FakeCharacteristic(), bytearray(old_status))
        assert client._status_version == status_version
        assert client.active_session_generation == recovered_generation

        settings_before = client.snapshot().settings
        assert settings_before is not None
        expected_settings_write = client_module.encode_settings_control(
            client_module.updated_settings(settings_before, eco_enabled=False)
        )
        await client.async_set_ac(False)
        await client.async_set_eco(False)
        assert recovered.writes == [
            client_module.encode_status_request(),
            client_module.encode_output_control(dc=True, ac=False, light=True),
            expected_settings_write,
        ]
    finally:
        allow_late_return.set()
        await client.async_stop()


@pytest.mark.asyncio
async def test_runtime_setup_cleanup_timeout_is_terminal_and_retains_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed cleanup stops retries and keeps ownership until release."""
    client = make_client()
    monkeypatch.setattr(runtime_setup, "RUNTIME_GATT_SETUP_TIMEOUT", 0.03)
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)

    notify_entered = asyncio.Event()
    allow_disconnect = asyncio.Event()
    fake = FakeClient()
    fake.services = Services()

    async def stalled_notify(characteristic: object, callback: Any) -> None:
        del characteristic, callback
        notify_entered.set()
        await asyncio.Event().wait()

    async def stalled_disconnect() -> None:
        fake.disconnect_calls += 1
        await allow_disconnect.wait()
        fake.is_connected = False

    fake.start_notify = stalled_notify  # type: ignore[method-assign]
    fake.disconnect = stalled_disconnect  # type: ignore[method-assign]
    establish_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        nonlocal establish_calls
        del args, kwargs
        establish_calls += 1
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    await client.async_start()
    try:
        await asyncio.wait_for(notify_entered.wait(), timeout=1.0)
        await asyncio.wait_for(client._runtime_terminal_event.wait(), timeout=1.0)
        assert client._connection_task is not None
        await asyncio.wait_for(client._connection_task, timeout=1.0)

        assert establish_calls == 1
        assert fake.is_connected
        assert fake.disconnect_calls >= 1
        assert client._client is require_bleak_client(fake)
        assert client.runtime_failure_reason is not None

        allow_disconnect.set()
        await client._disconnect_client()
        assert_fake_transport_disconnected(fake)
        assert_client_transport_released(client)
    finally:
        allow_disconnect.set()
        await client.async_stop()


def test_connection_failure_logs_sanitized_stage_without_observer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Runtime failures retain a direct log when HIL tracing is not attached."""
    client = make_client()
    sensitive_error = "backend failed for aa:bb:cc:dd:ee:ff"

    with caplog.at_level(logging.DEBUG, logger=client_module.__name__):
        client._record_connection_failure(
            "notification_subscription", 3, RuntimeError(sensitive_error)
        )

    assert "notification_subscription" in caplog.text
    assert "RuntimeError" in caplog.text
    assert sensitive_error not in caplog.text
    assert client.snapshot().last_error == "RuntimeError: notification_subscription"


@pytest.mark.asyncio
async def test_runtime_waits_for_current_session_status_only_within_readiness_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A subscribed session without valid status stays unready and times out."""
    client = make_client()
    observer = Mock(spec=ClientObserver)
    client.attach_observer(observer)
    connected = asyncio.Event()
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    def on_update() -> None:
        if client.snapshot().connected:
            connected.set()

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    client.set_update_callback(on_update)

    await client.async_start()
    try:
        await asyncio.wait_for(connected.wait(), timeout=0.5)
        with pytest.raises(TimeoutError):
            await client.async_wait_ready(0.01)

        assert not client._ready_event.is_set()
        assert client._status_monotonic is None
        assert fake.writes == [client_module.encode_status_request()]
        observer.connection.assert_any_call(
            "connect_failed",
            1,
            stage="first_telemetry",
            error_type="TimeoutError",
        )
    finally:
        await client.async_stop()
    assert fake.disconnect_calls == 1
    assert not fake.is_connected


@pytest.mark.asyncio
async def test_timeout_after_status_and_pending_disconnect_skips_first_telemetry_failure(
    status_frame: bytes,
) -> None:
    """Accepted current-session status is not misclassified after disconnect."""
    client = make_client()
    observer = Mock(spec=ClientObserver)
    client.attach_observer(observer)
    fake = FakeClient()
    generation = client._activate_session_generation()
    client._client = require_bleak_client(fake)
    client._connected = True
    client._last_status_request_monotonic = client._loop_time()
    notify = client._make_notification_handler(generation, require_bleak_client(fake))
    notify(require_bleak_characteristic(FakeCharacteristic()), bytearray(status_frame))
    assert client._session_status_notification_count == 1

    client._request_disconnect(client._advertisement_generation)
    with pytest.raises(TimeoutError):
        await client.async_wait_ready(0.01)

    observer.connection.assert_not_called()
