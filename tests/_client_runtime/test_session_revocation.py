"""Session revocation must be published before BLE transport release completes."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from bleak.exc import BleakError

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.device_client import setup as runtime_setup

from tests._client_runtime.support import (
    AutoStatusClient,
    Services,
    _emit_fake_callback,
    _make_fake_disconnected_callback,
    _runtime_owns_transport,
    connect_fake,
    connect_client_with_fake_transport,
    make_client,
)
from tests.ha_stubs import FakeDevice


def _session_generation(client: Any) -> int | None:
    return client.active_session_generation


@pytest.mark.parametrize("visible_state", ["connected", "hardware_revision"])
@pytest.mark.asyncio
async def test_disconnect_publishes_revocation_while_transport_is_retained(
    visible_state: str,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    class BlockedDisconnect(AutoStatusClient):
        async def disconnect(self) -> None:
            entered.set()
            await release.wait()
            await super().disconnect()
            finished.set()

    client = make_client()
    transport = BlockedDisconnect(b"status")
    connect_fake(client, transport)
    if visible_state == "hardware_revision":
        client._connected = False
        client._session_hardware_revision = ("0.3", 3)
    published: list[tuple[bool, str | None, int | None]] = []

    def publish() -> None:
        published.append(
            (
                client.snapshot().connected,
                client.snapshot().session_hardware_version,
                client.active_session_generation,
            )
        )

    client.set_update_callback(publish)
    task = asyncio.create_task(client._disconnect_client())
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert published == [(False, None, None)]
        assert _runtime_owns_transport(client, transport)
        assert client.diagnostic_summary().recovery.transport_retained is True
        assert transport.disconnect_calls == 0
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), timeout=1)
        await task

    assert client._client is None
    assert client.diagnostic_summary().recovery.transport_retained is False
    assert len(published) == 1


@pytest.mark.asyncio
async def test_disconnect_callback_failure_does_not_prevent_transport_release() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    class BlockedDisconnect(AutoStatusClient):
        async def disconnect(self) -> None:
            entered.set()
            await release.wait()
            await super().disconnect()
            finished.set()

    client = make_client()
    transport = BlockedDisconnect(b"status")
    connect_fake(client, transport)

    def fail_publish() -> None:
        raise RuntimeError("injected update callback failure")

    client.set_update_callback(fail_publish)
    task = asyncio.create_task(client._disconnect_client())
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert client._active_session_generation is None
        assert _runtime_owns_transport(client, transport)
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), timeout=1)
        await task

    assert client._client is None
    assert transport.disconnect_calls == 1


@pytest.mark.parametrize("release_error", (RuntimeError, BleakError))
@pytest.mark.asyncio
async def test_failed_release_publishes_revocation_and_retains_transport(
    release_error: type[Exception],
) -> None:
    class FailedRelease(AutoStatusClient):
        async def disconnect(self) -> None:
            if self.disconnect_calls == 0:
                self.disconnect_calls += 1
                if release_error is BleakError:
                    self.is_connected = False
                raise release_error("injected release failure")
            await super().disconnect()

    client = make_client()
    transport = FailedRelease(b"status")
    connect_fake(client, transport)
    published: list[tuple[bool, int | None]] = []
    client.set_update_callback(
        lambda: published.append(
            (client.snapshot().connected, client.active_session_generation)
        )
    )

    with pytest.raises(release_error, match="injected release failure"):
        await client._disconnect_client()

    assert published == [(False, None)]
    assert _runtime_owns_transport(client, transport)
    assert client.diagnostic_summary().recovery.transport_retained is True

    await client._disconnect_client()

    assert published == [(False, None)]
    assert client._client is None


@pytest.mark.asyncio
async def test_manual_reconnect_publishes_before_blocked_transport_release(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    """The public manual reconnect path revokes before its transport gate opens."""
    release_started = asyncio.Event()
    allow_release = asyncio.Event()
    released = asyncio.Event()

    class BlockedDisconnect(AutoStatusClient):
        async def disconnect(self) -> None:
            release_started.set()
            await allow_release.wait()
            await super().disconnect()
            released.set()

    client = make_client()
    transport = BlockedDisconnect(status_frame)
    await connect_client_with_fake_transport(client, transport, monkeypatch, [100.0])
    publications: list[tuple[bool, str | None, int | None]] = []

    def publish() -> None:
        snapshot = client.snapshot()
        publications.append(
            (
                snapshot.connected,
                snapshot.session_hardware_version,
                client.active_session_generation,
            )
        )

    client.set_update_callback(publish)
    task = asyncio.create_task(client.async_reconnect("Manual reconnect"))
    try:
        await asyncio.wait_for(release_started.wait(), timeout=1)
        assert publications == [(False, None, None)]
        assert _runtime_owns_transport(client, transport)
        assert client.diagnostic_summary().recovery.transport_retained
        assert not task.done()
    finally:
        allow_release.set()
        await asyncio.wait_for(released.wait(), timeout=1)
        await task

    assert client._client is None
    assert not client.diagnostic_summary().recovery.transport_retained
    assert publications == [(False, None, None)]


@pytest.mark.asyncio
async def test_transport_watchdog_revokes_with_status_still_fresh(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    """A real maintenance watchdog triggers revocation despite fresh status."""
    release_started = asyncio.Event()
    allow_release = asyncio.Event()
    released = asyncio.Event()

    class BlockedDisconnect(AutoStatusClient):
        async def disconnect(self) -> None:
            release_started.set()
            await allow_release.wait()
            await super().disconnect()
            released.set()

    options = ConnectionOptions(watchdog_timeout=5)
    client = make_client(options)
    transport = BlockedDisconnect(status_frame)
    clock = [100.0]
    await connect_client_with_fake_transport(client, transport, monkeypatch, clock)
    status_received_at = client._status_monotonic
    assert status_received_at == clock[0]
    publications: list[tuple[bool, str | None, int | None]] = []

    def publish() -> None:
        snapshot = client.snapshot()
        publications.append(
            (
                snapshot.connected,
                snapshot.session_hardware_version,
                client.active_session_generation,
            )
        )

    client.set_update_callback(publish)
    clock[0] += 1
    client._last_packet_monotonic = clock[0] - options.watchdog_timeout - 1
    client._wake_maintenance_loop()
    task = asyncio.create_task(client._maintenance_loop())
    try:
        await asyncio.wait_for(release_started.wait(), timeout=1)
        assert client._status_monotonic == status_received_at
        assert clock[0] - client._status_monotonic <= options.watchdog_timeout
        assert publications == [(False, None, None)]
        assert _runtime_owns_transport(client, transport)
        assert client.diagnostic_summary().recovery.transport_retained
    finally:
        client._stop_event.set()
        allow_release.set()
        await asyncio.wait_for(released.wait(), timeout=1)
        await task

    assert client._client is None
    assert not client.diagnostic_summary().recovery.transport_retained


@pytest.mark.parametrize("failure_stage", ("start_notify", "initial_write"))
@pytest.mark.asyncio
async def test_setup_failures_after_visible_state_revoke_before_blocked_release(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
    failure_stage: str,
) -> None:
    """StartNotify and initial-write failures revoke a visible setup session."""
    release_started = asyncio.Event()
    allow_release = asyncio.Event()
    released = asyncio.Event()
    revision_was_visible = asyncio.Event()

    class FailedSetupClient(AutoStatusClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            await super().start_notify(characteristic, callback)
            _emit_fake_callback(self, settings_frame)
            revision_was_visible.set()
            if failure_stage == "start_notify":
                raise RuntimeError("injected start_notify failure")

        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            if (
                failure_stage == "initial_write"
                and data == client_module.encode_status_request()
            ):
                raise RuntimeError("injected initial write failure")
            await super().write_gatt_char(characteristic, data, response=response)

        async def disconnect(self) -> None:
            release_started.set()
            await allow_release.wait()
            await super().disconnect()
            released.set()

    client = make_client()
    transport = FailedSetupClient(status_frame)
    transport.services = Services()
    establish_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> FailedSetupClient:
        nonlocal establish_calls
        del args, kwargs
        establish_calls += 1
        return transport

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    publications: list[tuple[bool, str | None, int | None]] = []

    def publish() -> None:
        snapshot = client.snapshot()
        publications.append(
            (
                snapshot.connected,
                snapshot.session_hardware_version,
                client.active_session_generation,
            )
        )

    client.set_update_callback(publish)
    task = asyncio.create_task(client._connect_once())
    try:
        await asyncio.wait_for(revision_was_visible.wait(), timeout=1)
        await asyncio.wait_for(release_started.wait(), timeout=1)
        assert establish_calls == 1
        assert _runtime_owns_transport(client, transport)
        assert client.active_session_generation is None
        assert client._session_hardware_revision is None
        assert publications.count((False, None, None)) == 1
        assert client.diagnostic_summary().recovery.transport_retained
    finally:
        allow_release.set()
        await asyncio.wait_for(released.wait(), timeout=1)
        result = await asyncio.gather(task, return_exceptions=True)

    assert isinstance(result[0], RuntimeError)
    assert client._client is None
    assert not client.diagnostic_summary().recovery.transport_retained


@pytest.mark.asyncio
async def test_setup_expiration_revokes_second_session_before_blocked_release(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    """The setup deadline clears generation and revision before cleanup blocks."""
    monkeypatch.setattr(runtime_setup, "RUNTIME_GATT_SETUP_TIMEOUT", 0.05)
    write_started = asyncio.Event()
    release_write = asyncio.Event()
    release_started = asyncio.Event()
    allow_release = asyncio.Event()
    released = asyncio.Event()
    revision_was_visible = asyncio.Event()
    establish_calls = 0

    class StableClient(AutoStatusClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            await super().start_notify(characteristic, callback)
            _emit_fake_callback(self, settings_frame)

    class ExpiringClient(AutoStatusClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            await super().start_notify(characteristic, callback)
            _emit_fake_callback(self, settings_frame)
            revision_was_visible.set()

        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            await super().write_gatt_char(characteristic, data, response=response)
            if (
                data == client_module.encode_status_request()
                and self.status_requests == 1
            ):
                write_started.set()
                await release_write.wait()

        async def disconnect(self) -> None:
            release_started.set()
            await allow_release.wait()
            await super().disconnect()
            released.set()

    client = make_client()
    first = StableClient(status_frame)
    first.services = Services()

    async def establish_first(*args: Any, **kwargs: Any) -> StableClient:
        del args, kwargs
        return first

    monkeypatch.setattr(client_module, "establish_connection", establish_first)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()
    _emit_fake_callback(first, settings_frame)
    await client.async_reconnect("Prepare second setup session")

    second = ExpiringClient(status_frame)
    second.services = Services()

    async def establish_second(*args: Any, **kwargs: Any) -> ExpiringClient:
        nonlocal establish_calls
        del args, kwargs
        establish_calls += 1
        return second

    monkeypatch.setattr(client_module, "establish_connection", establish_second)
    publications: list[tuple[bool, str | None, int | None]] = []

    def publish() -> None:
        snapshot = client.snapshot()
        publications.append(
            (
                snapshot.connected,
                snapshot.session_hardware_version,
                client.active_session_generation,
            )
        )

    client.set_update_callback(publish)
    task = asyncio.create_task(client._connect_once())
    try:
        await asyncio.wait_for(revision_was_visible.wait(), timeout=1)
        await asyncio.wait_for(write_started.wait(), timeout=1)
        await asyncio.wait_for(release_started.wait(), timeout=1)
        assert establish_calls == 1
        assert client.active_session_generation is None
        assert client._session_hardware_revision is None
        assert publications.count((False, None, None)) == 1
        assert _runtime_owns_transport(client, second)
        assert client.diagnostic_summary().recovery.transport_retained
    finally:
        release_write.set()
        allow_release.set()
        await asyncio.wait_for(released.wait(), timeout=1)
        result = await asyncio.gather(task, return_exceptions=True)

    assert isinstance(result[0], TimeoutError)
    assert client._client is None
    assert not client.diagnostic_summary().recovery.transport_retained


def test_setup_expiration_invalidation_clears_session_hardware_revision() -> None:
    client = make_client()
    client._connected = True
    client._active_session_generation = 1
    client._session_hardware_revision = ("0.3", 3)

    client._invalidate_runtime_session()

    assert client.active_session_generation is None
    assert client.snapshot().session_hardware_version is None
    assert client._session_hardware_revision is None


@pytest.mark.asyncio
async def test_old_session_callbacks_cannot_change_blocked_or_reconnected_session(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    """Saved GATT callbacks stay fenced during release and after generation 2."""
    release_started = asyncio.Event()
    release_transport = asyncio.Event()
    first_released = asyncio.Event()

    class BlockedDisconnect(AutoStatusClient):
        async def disconnect(self) -> None:
            release_started.set()
            await release_transport.wait()
            await super().disconnect()
            first_released.set()

    client = make_client()
    first = BlockedDisconnect(status_frame)
    second = AutoStatusClient(status_frame)
    clock = [100.0]
    await connect_client_with_fake_transport(client, first, monkeypatch, clock)
    old_notification = first.notification_callback
    if old_notification is None:
        raise AssertionError("generation 1 notification callback was not registered")
    old_disconnect = _make_fake_disconnected_callback(client, 1)
    release_task = asyncio.create_task(client._disconnect_client())
    try:
        await asyncio.wait_for(release_started.wait(), timeout=1)
        revoked = client.snapshot()
        _emit_fake_callback(first, settings_frame)
        old_disconnect(first)
        assert client.snapshot() == revoked
        assert client.active_session_generation is None

        release_transport.set()
        await asyncio.wait_for(first_released.wait(), timeout=1)
        await release_task
        await connect_client_with_fake_transport(client, second, monkeypatch, clock)
        assert _session_generation(client) == 2
        before_stale = client.snapshot()
        _emit_fake_callback(first, status_frame)
        _emit_fake_callback(first, settings_frame)
        old_disconnect(first)
        assert client.snapshot() == before_stale
        assert _session_generation(client) == 2

        _emit_fake_callback(second, status_frame)
        assert client.snapshot() != before_stale
        assert _session_generation(client) == 2
    finally:
        release_transport.set()
        if client._client is not None:
            await client._disconnect_client()
