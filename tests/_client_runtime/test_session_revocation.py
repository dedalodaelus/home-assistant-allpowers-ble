"""Session revocation must be published before BLE transport release completes."""

from __future__ import annotations

import asyncio
from typing import Any
import pytest

from tests._client_runtime.support import (
    AutoStatusClient,
    _emit_fake_callback,
    _make_fake_disconnected_callback,
    _runtime_owns_transport,
    connect_fake,
    connect_client_with_fake_transport,
    make_client,
)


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


@pytest.mark.asyncio
async def test_failed_release_publishes_revocation_and_retains_transport() -> None:
    class FailedRelease(AutoStatusClient):
        async def disconnect(self) -> None:
            if self.disconnect_calls == 0:
                self.disconnect_calls += 1
                raise RuntimeError("injected release failure")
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

    with pytest.raises(RuntimeError, match="injected release failure"):
        await client._disconnect_client()

    assert published == [(False, None)]
    assert _runtime_owns_transport(client, transport)
    assert client.diagnostic_summary().recovery.transport_retained is True

    await client._disconnect_client()

    assert published == [(False, None)]
    assert client._client is None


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
