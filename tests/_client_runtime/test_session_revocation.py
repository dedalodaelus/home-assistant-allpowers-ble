"""Session revocation must be published before BLE transport release completes."""

from __future__ import annotations

import asyncio
import pytest

from tests._client_runtime.support import (
    AutoStatusClient,
    _runtime_owns_transport,
    connect_fake,
    make_client,
)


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
