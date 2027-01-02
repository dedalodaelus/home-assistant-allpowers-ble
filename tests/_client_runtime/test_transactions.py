"""Connection-loop, maintenance, probing, and lifecycle tests."""

from __future__ import annotations

import asyncio
from time import monotonic
from types import SimpleNamespace
from typing import Any, cast

from bleak import BleakClient
import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import (
    NotConnectedError,
)
from custom_components.allpowers_ble.device_client.models import ConnectedRoute
from custom_components.allpowers_ble.device_client.decisions.transactions import (
    PendingOutputTransaction,
    PendingSettingsTransaction,
    TransactionPhase,
)
from tests.hil.support.capture_fixtures import _attach_capture, new_capture
from tests._client_runtime.support import (
    IterationStop,
    _emit_fake_disconnect,
    _emit_fake_notification,
    _make_fake_disconnected_callback,
    _make_fake_notification_handler,
    _runtime_ready_is_set,
    _runtime_status_is_present,
    _session_notification_count,
    _set_client_transport,
    connect_fake,
    fake_notification_characteristic,
    make_client,
)
from tests.ha_stubs import (
    FakeBleakError,
    FakeCharacteristic,
    FakeClient,
)
from tests.helpers import settings, status


@pytest.mark.asyncio
async def test_stale_status_request_failure_preserves_newer_recovery_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    request_started = asyncio.Event()
    fail_request = asyncio.Event()

    async def blocked_request(**kwargs: Any) -> None:
        del kwargs
        request_started.set()
        await fail_request.wait()
        raise RuntimeError("stale request failed")

    monkeypatch.setattr(client, "async_request_status", blocked_request)
    request = asyncio.create_task(
        client._request_maintenance_status(expected_session_generation=1)
    )
    await request_started.wait()
    client._arm_runtime_status_poll(2, 2)
    fail_request.set()

    with pytest.raises(RuntimeError, match="stale request failed"):
        await request

    assert client._runtime_status_poll_id == 2
    assert client._runtime_status_poll_generation == 2


@pytest.mark.asyncio
async def test_status_notification_during_failed_write_cannot_recover_runtime(
    status_frame: bytes,
) -> None:
    client = make_client()

    class NotifyThenFailClient(FakeClient):
        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            await super().write_gatt_char(
                characteristic,
                data,
                response=response,
            )
            assert self.notification_callback is not None
            self.notification_callback(
                FakeCharacteristic(),
                bytearray(status_frame),
            )
            raise RuntimeError("write failed after status notification")

    fake = NotifyThenFailClient()
    connect_fake(client, fake)
    fake.notification_callback = _make_fake_notification_handler(client, 1, fake)
    client._status = status()
    client._status_monotonic = monotonic()
    client._ready_event.set()
    client._connection_task = asyncio.current_task()
    client._maintenance_task = asyncio.current_task()
    client._runtime_failure_count = 1
    client._runtime_status_poll_counter = 1
    client._arm_runtime_status_poll(1, 1)
    client._runtime_status_poll_write_completed_id = 1
    client._runtime_status_poll_response_id = 1
    client._runtime_status_poll_cycle_completed_id = 1

    with pytest.raises(RuntimeError, match="write failed after"):
        await client._request_maintenance_status(expected_session_generation=1)

    assert client._runtime_failure_count == 1
    assert client.functional_recovery_count == 0
    assert not client._functional_health_event.is_set()
    assert client._runtime_status_poll_id is None


@pytest.mark.asyncio
async def test_delayed_status_response_completes_successful_maintenance_poll(
    status_frame: bytes,
) -> None:
    client = make_client()
    fake = connect_fake(client)
    fake.notification_callback = _make_fake_notification_handler(client, 1, fake)
    client._status = status()
    client._status_monotonic = monotonic()
    client._ready_event.set()
    client._connection_task = asyncio.current_task()
    client._maintenance_task = asyncio.current_task()
    client._runtime_failure_count = 1

    poll_id = await client._request_maintenance_status(expected_session_generation=1)
    assert client._runtime_status_poll_write_completed_id == poll_id
    assert client.functional_recovery_count == 0

    client._runtime_status_poll_cycle_completed_id = poll_id
    _emit_fake_notification(client, status_frame)

    assert client.functional_recovery_count == 1
    assert client._runtime_failure_count == 0
    assert client._functional_health_event.is_set()


@pytest.mark.asyncio
async def test_replaced_status_poll_is_not_marked_as_write_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = connect_fake(client)
    original_write = fake.write_gatt_char

    async def replace_poll_during_write(
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        await original_write(characteristic, data, response=response)
        client._runtime_status_poll_id = -1

    monkeypatch.setattr(fake, "write_gatt_char", replace_poll_during_write)
    poll_id = await client._request_maintenance_status(expected_session_generation=1)

    assert client._runtime_status_poll_id == -1
    assert client._runtime_status_poll_write_completed_id is None
    assert poll_id != client._runtime_status_poll_id


@pytest.mark.asyncio
async def test_failed_maintenance_status_write_clears_poll_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = connect_fake(client)

    async def fail_write(
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        raise RuntimeError("status write failed")

    monkeypatch.setattr(fake, "write_gatt_char", fail_write)

    with pytest.raises(RuntimeError, match="status write failed"):
        await client._request_maintenance_status(expected_session_generation=1)

    assert client._runtime_status_poll_id is None
    assert client._runtime_status_poll_write_completed_id is None


@pytest.mark.asyncio
async def test_maintenance_status_poll_requires_active_session() -> None:
    client = make_client()

    with pytest.raises(NotConnectedError, match="No active BLE session"):
        await client._request_maintenance_status()

    assert client._runtime_status_poll_counter == 0


def test_update_callback_failure_is_logged_without_escaping(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = make_client()

    def fail_update() -> None:
        raise RuntimeError("injected update publication failure")

    client.set_update_callback(fail_update)
    client._emit_update()

    assert "update callback failed" in caplog.text
    assert "injected update publication failure" in caplog.text


@pytest.mark.asyncio
async def test_disconnected_callback_handles_loop_states() -> None:
    client = make_client()
    _emit_fake_disconnect(client, FakeClient())
    assert not client._disconnect_event.is_set()

    client._loop = asyncio.get_running_loop()
    _emit_fake_disconnect(client, FakeClient())
    await asyncio.sleep(0)
    assert client._disconnect_event.is_set()

    client._disconnect_event.clear()
    client._loop = SimpleNamespace(is_closed=lambda: True)  # type: ignore[assignment]
    _emit_fake_disconnect(client, FakeClient())
    assert not client._disconnect_event.is_set()


@pytest.mark.asyncio
async def test_disconnect_waits_for_in_flight_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BlockingWriteClient(FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.write_started = asyncio.Event()
            self.release_write = asyncio.Event()

        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            self.write_started.set()
            await self.release_write.wait()
            await super().write_gatt_char(characteristic, data, response=response)

    client = make_client()
    fake = BlockingWriteClient()
    connect_fake(client, fake)
    client._status = status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    client._status_monotonic = monotonic()
    client._settings = settings()
    client._settings_monotonic = monotonic()
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)

    write_task = asyncio.create_task(client.async_set_ac(True))
    await fake.write_started.wait()

    disconnect_task = asyncio.create_task(client._disconnect_client())
    await asyncio.sleep(0)
    assert not disconnect_task.done()

    fake.release_write.set()
    await write_task
    await disconnect_task

    assert fake.disconnect_calls == 1
    assert not client.snapshot().connected


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_session_invalidation_during_gatt_write_emits_one_failed_terminal(
    group: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BlockingWriteClient(FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.write_started = asyncio.Event()
            self.release_write = asyncio.Event()

        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            self.write_started.set()
            await self.release_write.wait()
            await super().write_gatt_char(characteristic, data, response=response)

    client = make_client()
    fake = BlockingWriteClient()
    connect_fake(client, fake)
    client._status = status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    client._status_monotonic = monotonic()
    settings_snapshot = settings()
    client._settings = settings_snapshot
    client._settings_monotonic = monotonic()
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    capture = new_capture()
    _attach_capture(client, capture)

    command = (
        client.async_set_ac(True)
        if group == "output"
        else client.async_set_eco(not settings_snapshot.eco_enabled)
    )
    write_task = asyncio.create_task(command)
    await fake.write_started.wait()
    client._disconnect_event.set()
    client._invalidate_runtime_session()
    fake.release_write.set()

    with pytest.raises(NotConnectedError, match="session changed"):
        await write_task

    terminal = [
        row["event"]
        for row in capture.events
        if row["event"]
        in {
            "transaction_confirmed",
            "transaction_timed_out",
            "transaction_abandoned",
            "transaction_failed",
        }
    ]
    assert terminal == ["transaction_failed"]


@pytest.mark.asyncio
async def test_cancelled_transport_write_releases_operation_lock() -> None:
    class BlockingWriteClient(FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.write_started = asyncio.Event()
            self.release_write = asyncio.Event()

        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            self.write_started.set()
            await self.release_write.wait()
            await super().write_gatt_char(characteristic, data, response=response)

    client = make_client()
    fake = BlockingWriteClient()
    connect_fake(client, fake)

    first = asyncio.create_task(client.async_request_status())
    await fake.write_started.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    fake.release_write.set()
    await client.async_request_status()

    assert len(fake.writes) == 1


@pytest.mark.parametrize("kind", ["output", "settings"])
def test_failed_old_session_write_preserves_newer_pending_transaction(
    kind: str,
) -> None:
    from custom_components.allpowers_ble.device_client import transactions as module

    owner: Any = SimpleNamespace(
        _active_session_generation=2,
        _status_version=3,
        _settings_version=4,
        _pending_output_transaction=None,
        _pending_settings_transaction=None,
        _output_blocked_until_version=None,
        _settings_blocked_until_version=None,
        _emit_update=lambda: None,
    )
    failed: PendingOutputTransaction | PendingSettingsTransaction
    newer: PendingOutputTransaction | PendingSettingsTransaction
    if kind == "output":
        failed = PendingOutputTransaction(
            session_generation=1,
            source_version=2,
            target_dc=True,
            target_ac=False,
            target_light=False,
            sent_monotonic=10,
            confirm_deadline_monotonic=20,
            phase=TransactionPhase.SENDING,
        )
        newer = PendingOutputTransaction(
            session_generation=2,
            source_version=3,
            target_dc=False,
            target_ac=True,
            target_light=False,
            sent_monotonic=11,
            confirm_deadline_monotonic=21,
            phase=TransactionPhase.SENDING,
        )
        owner._pending_output_transaction = newer
    else:
        from tests.helpers import settings

        failed = PendingSettingsTransaction(
            session_generation=1,
            source_version=3,
            target=settings(),
            sent_monotonic=10,
            confirm_deadline_monotonic=20,
            phase=TransactionPhase.SENDING,
        )
        newer = PendingSettingsTransaction(
            session_generation=2,
            source_version=4,
            target=settings(),
            sent_monotonic=11,
            confirm_deadline_monotonic=21,
            phase=TransactionPhase.SENDING,
        )
        owner._pending_settings_transaction = newer

    module._clear_failed_transaction(owner, failed)

    pending = (
        owner._pending_output_transaction
        if kind == "output"
        else owner._pending_settings_transaction
    )
    assert pending is newer
    assert owner._output_blocked_until_version is None
    assert owner._settings_blocked_until_version is None


def test_submitted_transaction_ignores_slot_cleared_during_transport() -> None:
    from custom_components.allpowers_ble.device_client import transactions as module

    assert module._submitted_transaction(cast(Any, None), None, 30) is None


@pytest.mark.asyncio
async def test_session_generation_rejects_stale_disconnect_and_notifications(
    status_frame: bytes,
) -> None:
    client = make_client()
    loop = asyncio.get_running_loop()
    client._loop = loop
    assert _session_notification_count(client) is None

    first = FakeClient()
    second = FakeClient()

    generation_one = client._activate_session_generation()
    assert _session_notification_count(client) == 0
    _set_client_transport(client, first)
    stale_disconnect = _make_fake_disconnected_callback(client, generation_one)
    stale_notify = _make_fake_notification_handler(client, generation_one, first)

    client._disconnect_event.clear()
    client._retry_after_route_generation = 2
    client._retry_route_generation = 7
    stale_disconnect(first)

    generation_two = client._activate_session_generation()
    assert _session_notification_count(client) == 0
    _set_client_transport(client, second)
    client._connected = True
    active_disconnect = _make_fake_disconnected_callback(client, generation_two)
    active_notify = _make_fake_notification_handler(client, generation_two, second)

    stale_notify(fake_notification_characteristic(), bytearray(status_frame))
    assert not _runtime_status_is_present(client)
    assert not _runtime_ready_is_set(client)
    assert _session_notification_count(client) == 0

    active_notify(fake_notification_characteristic(), bytearray(status_frame))
    assert _runtime_status_is_present(client)
    assert _runtime_ready_is_set(client)
    current_route = (generation_two, ConnectedRoute())
    client._connected_route = current_route
    assert _session_notification_count(client) == 1
    active_notify(fake_notification_characteristic(), bytearray(status_frame))
    assert _session_notification_count(client) == 2
    current_status = client._status
    assert _session_notification_count(client) == 2
    active_notify(fake_notification_characteristic(), bytearray(b"malformed"))
    assert _session_notification_count(client) == 2

    await asyncio.sleep(0)
    assert not client._disconnect_event.is_set()
    assert client._retry_after_route_generation == 2
    assert client._active_session_generation == generation_two
    assert client._client is cast(BleakClient, second)
    assert client._connected_route == current_route
    assert client._status is current_status
    assert client._ready_event.is_set()

    stale_disconnect(first)
    await asyncio.sleep(0)
    assert not client._disconnect_event.is_set()

    active_disconnect(second)
    await asyncio.sleep(0)
    assert client._disconnect_event.is_set()
    assert client._retry_after_route_generation == 7

    generation_three = client._activate_session_generation()
    assert generation_three != generation_two
    assert _session_notification_count(client) == 0
    active_notify(fake_notification_characteristic(), bytearray(status_frame))
    assert _session_notification_count(client) == 0


@pytest.mark.asyncio
async def test_current_disconnect_callback_still_reconnects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    client._loop = asyncio.get_running_loop()
    first = FakeClient()
    second = FakeClient()
    attempts = 0
    wait_calls = 0
    callback_ready = asyncio.Event()
    callbacks: list[Any] = []

    async def connect() -> None:
        nonlocal attempts
        attempts += 1
        generation = client._activate_session_generation()
        transport = first if attempts == 1 else second
        _set_client_transport(client, transport)
        client._connected = True
        callbacks.append(_make_fake_disconnected_callback(client, generation))
        if attempts == 1:
            callback_ready.set()
        else:
            client._stop_event.set()
            client._disconnect_event.set()

    async def disconnect() -> None:
        client._invalidate_runtime_session()
        client._client = None

    async def wait_for_retry(*, after_generation: int, timeout: float) -> bool:
        nonlocal wait_calls
        del after_generation, timeout
        wait_calls += 1
        return wait_calls == 1

    monkeypatch.setattr(client, "_connect_once", connect)
    monkeypatch.setattr(client, "_disconnect_client", disconnect)
    monkeypatch.setattr(client, "_wait_for_retry_trigger", wait_for_retry)
    connection = asyncio.create_task(client._connection_loop())
    try:
        await asyncio.wait_for(callback_ready.wait(), timeout=0.2)
        callbacks[0](first)
        await asyncio.wait_for(connection, timeout=0.5)
        assert attempts == 2
        assert client.snapshot().statistics.reconnects == 1
    finally:
        if not connection.done():
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)


@pytest.mark.asyncio
async def test_scheduled_status_refresh_runs_and_handles_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    connect_fake(client)
    monkeypatch.setattr(client_module, "COMMAND_REFRESH_DELAY", 0)
    calls = 0

    async def request() -> None:
        nonlocal calls
        calls += 1

    monkeypatch.setattr(client, "async_request_status", request)
    client._schedule_status_refresh()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert calls == 1
    assert client._refresh_task is None

    old = asyncio.create_task(asyncio.sleep(100))
    client._refresh_task = old
    client._schedule_status_refresh()
    assert old.cancelling()
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    async def disconnected() -> None:
        raise NotConnectedError("offline")

    monkeypatch.setattr(client, "async_request_status", disconnected)
    await client._delayed_status_refresh()


@pytest.mark.asyncio
async def test_maintenance_status_request_and_ble_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requester = make_client()
    requester._connected = True
    requester._connected_monotonic = monotonic()
    requester._last_packet_monotonic = monotonic()
    requester._active_session_generation = 1
    requester._stop_event = IterationStop()  # type: ignore[assignment]
    requests = 0

    async def request(**kwargs: Any) -> None:
        assert kwargs["_maintenance_poll_id"] > 0
        nonlocal requests
        requests += 1

    monkeypatch.setattr(requester, "async_request_status", request)
    await requester._maintenance_loop()
    assert requests == 1

    requester._stop_event = IterationStop()  # type: ignore[assignment]

    async def fail_request(**kwargs: Any) -> None:
        assert kwargs["_maintenance_poll_id"] > 0
        raise FakeBleakError("radio")

    monkeypatch.setattr(requester, "async_request_status", fail_request)
    await requester._maintenance_loop()


@pytest.mark.asyncio
async def test_delayed_refresh_propagates_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    monkeypatch.setattr(client_module, "COMMAND_REFRESH_DELAY", 100)
    task = asyncio.create_task(client._delayed_status_refresh())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
