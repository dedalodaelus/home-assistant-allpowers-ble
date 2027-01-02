"""Probe ownership reservation and cancellation race regressions."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.device_client import probe as probe_module
from tests._client_runtime.client_runtime_probe_support import (
    ProbeClient,
    ProbeClientWithStopNotify,
    _probe_for_cleanup_test,
)
from tests.ha_stubs import FakeDevice
from tests.helpers import FakeHass
from tests._client_runtime.support import make_client
from custom_components.allpowers_ble.device_client.options import ConnectionOptions


@pytest.mark.asyncio
async def test_runtime_cleanup_tracking_requires_completed_disconnect() -> None:
    client = make_client()
    hass = client._hass
    address = client._address.upper()
    transport = ProbeClient([])
    reservation = client_module._ProbeTransportLease(
        owner_kind="runtime",
        client=transport,  # type: ignore[arg-type]
    )
    client._runtime_transport_reservation = reservation
    client_module._probe_transport_leases(hass, create=True)[address] = reservation
    reservation.acquisition_pending = True
    assert not client_module._release_probe_transport_reservation(
        hass, address, reservation
    )
    reservation.acquisition_pending = False
    assert not client_module._release_probe_transport_reservation(
        hass, address, reservation
    )

    task = asyncio.create_task(asyncio.sleep(0))
    client._track_runtime_cleanup_task(reservation, task)
    client._track_runtime_cleanup_task(reservation, task)
    await task
    await asyncio.sleep(0)
    assert not reservation.release_confirmed
    assert address in client_module._probe_transport_leases(hass)

    transport.is_connected = False
    retry = asyncio.create_task(asyncio.sleep(0))
    client._track_runtime_cleanup_task(reservation, retry)
    await retry
    await asyncio.sleep(0)
    assert reservation.release_confirmed


@pytest.mark.asyncio
async def test_connect_discards_transport_returned_after_session_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connector result for a revoked generation is cleaned without GATT IO."""
    client = make_client()
    entered = asyncio.Event()
    release = asyncio.Event()
    transport = ProbeClient([])

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        entered.set()
        await release.wait()
        return transport

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    connect_task = asyncio.create_task(client._connect_once())
    try:
        await asyncio.wait_for(entered.wait(), timeout=0.5)
        client._invalidate_runtime_session()
        release.set()
        await asyncio.wait_for(connect_task, timeout=1.0)
        assert transport.notification_callback is None
        assert transport.writes == []
        assert transport.disconnect_calls == 1
    finally:
        release.set()
        if not connect_task.done():
            connect_task.cancel()
            await asyncio.wait_for(
                asyncio.gather(connect_task, return_exceptions=True), timeout=1.0
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cancel_parent", "fail_cleanup"),
    [(False, True), (True, False), (True, True)],
)
async def test_invalidated_transport_cleanup_joins_and_preserves_outcome(
    monkeypatch: pytest.MonkeyPatch,
    cancel_parent: bool,
    fail_cleanup: bool,
) -> None:
    """Finite cleanup remains joined across cancellation and teardown failure."""
    client = make_client()
    connector_entered = asyncio.Event()
    release_connector = asyncio.Event()
    cleanup_entered = asyncio.Event()
    release_cleanup = asyncio.Event()

    class GatedDisconnectClient(ProbeClient):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            self.is_connected = False
            cleanup_entered.set()
            await release_cleanup.wait()
            if fail_cleanup:
                raise RuntimeError("injected stale cleanup failure")

    transport = GatedDisconnectClient([])

    async def establish(*args: Any, **kwargs: Any) -> GatedDisconnectClient:
        del args, kwargs
        connector_entered.set()
        await release_connector.wait()
        return transport

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    connect_task = asyncio.create_task(client._connect_once())
    try:
        await asyncio.wait_for(connector_entered.wait(), timeout=0.5)
        client._invalidate_runtime_session()
        release_connector.set()
        await asyncio.wait_for(cleanup_entered.wait(), timeout=0.5)
        assert not connect_task.done()
        reservation = client._runtime_transport_reservation
        assert reservation is not None
        assert reservation.pending_tasks
        assert reservation.pending_tasks[0] is not connect_task

        if cancel_parent:
            connect_task.cancel()
            await asyncio.sleep(0)
            assert not connect_task.done()

        release_cleanup.set()
        if cancel_parent:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(connect_task, timeout=1.0)
        elif fail_cleanup:
            with pytest.raises(RuntimeError, match="injected stale cleanup failure"):
                await asyncio.wait_for(connect_task, timeout=1.0)
        else:
            await asyncio.wait_for(connect_task, timeout=1.0)
        assert transport.disconnect_calls == 1
        assert not transport.is_connected
        if fail_cleanup:
            await asyncio.sleep(0)
            assert reservation.unresolved
            assert not reservation.release_confirmed
            assert (
                client_module._probe_transport_leases(client._hass)[
                    client._address.upper()
                ]
                is reservation
            )
    finally:
        release_connector.set()
        release_cleanup.set()
        if not connect_task.done():
            connect_task.cancel()
            await asyncio.wait_for(
                asyncio.gather(connect_task, return_exceptions=True), timeout=1.0
            )


@pytest.mark.asyncio
async def test_runtime_disconnect_explicitly_cleans_unpublished_transport() -> None:
    client = make_client()
    transport = ProbeClient([])
    transport.is_connected = False
    reservation = client_module._ProbeTransportLease(
        owner_kind="runtime",
        client=transport,  # type: ignore[arg-type]
    )
    client._runtime_transport_reservation = reservation
    client_module._probe_transport_leases(client._hass, create=True)[
        client._address.upper()
    ] = reservation

    await client._disconnect_client()
    await asyncio.sleep(0)

    assert transport.disconnect_calls == 1
    assert reservation.release_confirmed
    assert client._runtime_transport_reservation is None


@pytest.mark.asyncio
async def test_runtime_disconnect_ignores_stale_session_generation() -> None:
    client = make_client()
    reservation = client_module._ProbeTransportLease(owner_kind="runtime")
    client._runtime_transport_reservation = reservation
    generation = client._activate_session_generation()
    client._connected = True

    await client._disconnect_client(expected_session_generation=generation + 1)

    assert client._connected
    assert client._active_session_generation == generation
    assert not reservation.release_confirmed
    assert client._runtime_transport_reservation is reservation


@pytest.mark.asyncio
async def test_runtime_cleanup_without_reservation_uses_base_teardown() -> None:
    client = make_client()
    transport = ProbeClient([])

    await client._cleanup_failed_connection(
        cast(client_module.BleakClient, transport), published=False
    )

    assert transport.disconnect_calls == 1
    assert not transport.is_connected


@pytest.mark.asyncio
async def test_runtime_disconnect_retains_lease_if_backend_stays_connected() -> None:
    client = make_client()

    class StillConnectedClient(ProbeClient):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1

    transport = StillConnectedClient([])
    reservation = client_module._ProbeTransportLease(
        owner_kind="runtime",
        client=transport,  # type: ignore[arg-type]
    )
    client._runtime_transport_reservation = reservation
    address = client._address.upper()
    client_module._probe_transport_leases(client._hass, create=True)[address] = (
        reservation
    )

    with pytest.raises(RuntimeError, match="remained connected"):
        await client._disconnect_client()
    await asyncio.sleep(0)

    assert transport.disconnect_calls == 1
    assert reservation.unresolved
    assert not reservation.release_confirmed
    assert client_module._probe_transport_leases(client._hass)[address] is reservation


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_stage", ["establish", "notify", "write"])
async def test_probe_preserves_external_cancellation_absorbed_by_backend(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    cancel_stage: str,
) -> None:
    entered_stage = asyncio.Event()
    calls: list[str] = []

    class SwallowingClient(ProbeClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            calls.append("notify")
            await super().start_notify(characteristic, callback)
            if cancel_stage == "notify":
                entered_stage.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return

        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            calls.append("write")
            if cancel_stage == "write":
                entered_stage.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return
            await super().write_gatt_char(characteristic, data, response=response)

    fake = SwallowingClient([status_frame])

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        calls.append("establish")
        if cancel_stage == "establish":
            entered_stage.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return fake
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    probe = asyncio.create_task(
        client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="aa:bb:cc:dd:ee:ff",
            advertised_name="ALLPOWERS R600",
            timeout=1.0,
        )
    )
    try:
        await asyncio.wait_for(entered_stage.wait(), timeout=0.5)
        probe.cancel()
        with pytest.raises(asyncio.CancelledError):
            await probe
    finally:
        if not probe.done():
            probe.cancel()
            await asyncio.gather(probe, return_exceptions=True)

    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert (
        "write" not in calls if cancel_stage != "write" else calls.count("write") == 1
    )


@pytest.mark.asyncio
async def test_cancelling_probe_cleanup_task_retains_running_stage(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    cleanup_task: asyncio.Task[Any] | None = None
    stop_started = asyncio.Event()
    hass = FakeHass()

    class CancellationResistantStopClient(ProbeClientWithStopNotify):
        async def stop_notify(self, characteristic: object) -> None:
            await super().stop_notify(characteristic)
            stop_started.set()
            assert cleanup_task is not None
            cleanup_task.cancel()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0.03)

    fake = CancellationResistantStopClient([status_frame])
    original_cleanup = probe_module.cleanup_probe_client

    async def capture_cleanup_task(*args: Any, **kwargs: Any) -> Any:
        nonlocal cleanup_task
        cleanup_task = asyncio.current_task()
        return await original_cleanup(*args, **kwargs)

    monkeypatch.setattr(probe_module, "cleanup_probe_client", capture_cleanup_task)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(
            _probe_for_cleanup_test(monkeypatch, fake, timeout=0.5, hass=hass),
            timeout=0.5,
        )

    assert stop_started.is_set()
    assert fake.disconnect_calls == 0
    lease = hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY]["AA:BB:CC:DD:EE:FF"]
    assert lease.client is fake
    assert any(not task.done() for task in lease.pending_tasks)
    await asyncio.gather(*lease.pending_tasks, return_exceptions=True)
    assert all(task.done() for task in lease.pending_tasks)


@pytest.mark.asyncio
async def test_outer_cancellation_preserves_completed_cleanup_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_cleanup() -> Any:
        raise RuntimeError("cleanup failed")

    cleanup_task = asyncio.create_task(fail_cleanup())
    await asyncio.sleep(0)
    assert cleanup_task.done()

    def cancelled_shield(_task: asyncio.Task[Any]) -> Any:
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "shield", cancelled_shield)

    outcome, primary_error = await probe_module._await_cleanup_outcome(
        cleanup_task,
        primary_error=None,
        tracked_tasks=[],
    )

    assert isinstance(primary_error, asyncio.CancelledError)
    assert isinstance(outcome.error, RuntimeError)


@pytest.mark.asyncio
async def test_runtime_reservation_covers_active_session_and_releases_on_disconnect(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    hass = FakeHass()
    runtime = client_module.AllpowersBLEClient(
        hass=hass,  # type: ignore[arg-type]
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    fake = ProbeClient([status_frame])

    async def establish(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    await runtime._connect_once()

    reservation = hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY][
        "AA:BB:CC:DD:EE:FF"
    ]
    assert reservation.owner_kind == "runtime"
    assert reservation.client is fake
    assert runtime.snapshot().status is not None
    with pytest.raises(client_module.ProbeTransportBusyError):
        client_module._reserve_probe_transport(hass, "AA:BB:CC:DD:EE:FF")  # type: ignore[arg-type]

    await runtime._disconnect_client()

    assert not fake.is_connected
    assert client_module._PROBE_TRANSPORT_LEASES_KEY not in hass.data


@pytest.mark.asyncio
async def test_runtime_disconnect_joins_pending_transport_cleanup() -> None:
    hass = FakeHass()
    runtime = client_module.AllpowersBLEClient(
        hass=hass,  # type: ignore[arg-type]
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    disconnect_entered = asyncio.Event()
    release_disconnect = asyncio.Event()

    class BlockingDisconnectClient(ProbeClient):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            self.is_connected = False
            disconnect_entered.set()
            await release_disconnect.wait()

    transport = BlockingDisconnectClient([])
    reservation = client_module._ProbeTransportLease(
        owner_kind="runtime",
        client=transport,  # type: ignore[arg-type]
    )
    runtime._runtime_transport_reservation = reservation
    client_module._probe_transport_leases(
        hass,  # type: ignore[arg-type]
        create=True,
    )["AA:BB:CC:DD:EE:FF"] = reservation
    pending_cleanup = asyncio.create_task(transport.disconnect())
    runtime._track_runtime_cleanup_task(reservation, pending_cleanup)
    disconnect_task: asyncio.Task[None] | None = None
    try:
        await asyncio.wait_for(disconnect_entered.wait(), timeout=0.5)
        disconnect_task = asyncio.create_task(runtime._disconnect_client())
        await asyncio.sleep(0)
        assert not disconnect_task.done()
        assert transport.disconnect_calls == 1
        with pytest.raises(client_module.ProbeTransportBusyError):
            client_module._reserve_probe_transport(hass, "AA:BB:CC:DD:EE:FF")  # type: ignore[arg-type]

        release_disconnect.set()
        await asyncio.wait_for(disconnect_task, timeout=1.0)
        assert transport.disconnect_calls == 1
        assert client_module._PROBE_TRANSPORT_LEASES_KEY not in hass.data
    finally:
        release_disconnect.set()
        if disconnect_task is not None and not disconnect_task.done():
            await asyncio.wait_for(
                asyncio.gather(disconnect_task, return_exceptions=True), timeout=1.0
            )
        if not pending_cleanup.done():
            await asyncio.wait_for(pending_cleanup, timeout=1.0)


@pytest.mark.asyncio
async def test_runtime_disconnect_does_not_clean_replaced_reservation() -> None:
    hass = FakeHass()
    runtime = client_module.AllpowersBLEClient(
        hass=hass,  # type: ignore[arg-type]
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    base_disconnect_entered = asyncio.Event()
    release_base_disconnect = asyncio.Event()

    class BlockingDisconnectClient(ProbeClient):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            self.is_connected = False
            base_disconnect_entered.set()
            await release_base_disconnect.wait()

    published_client = BlockingDisconnectClient([])
    reservation_client = ProbeClient([])
    runtime._client = cast(client_module.BleakClient, published_client)
    reservation = client_module._ProbeTransportLease(
        owner_kind="runtime",
        client=reservation_client,  # type: ignore[arg-type]
    )
    runtime._runtime_transport_reservation = reservation
    client_module._probe_transport_leases(
        hass,  # type: ignore[arg-type]
        create=True,
    )["AA:BB:CC:DD:EE:FF"] = reservation
    disconnect_task = asyncio.create_task(runtime._disconnect_client())
    try:
        await asyncio.wait_for(base_disconnect_entered.wait(), timeout=0.5)
        runtime._runtime_transport_reservation = None
        release_base_disconnect.set()
        await asyncio.wait_for(disconnect_task, timeout=1.0)
        assert published_client.disconnect_calls == 1
        assert reservation_client.disconnect_calls == 0
        assert reservation_client.is_connected
    finally:
        release_base_disconnect.set()
        if not disconnect_task.done():
            await asyncio.wait_for(
                asyncio.gather(disconnect_task, return_exceptions=True), timeout=1.0
            )


@pytest.mark.asyncio
async def test_runtime_disconnect_preserves_replaced_client_reference() -> None:
    hass = FakeHass()
    runtime = client_module.AllpowersBLEClient(
        hass=hass,  # type: ignore[arg-type]
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    disconnect_entered = asyncio.Event()
    release_disconnect = asyncio.Event()

    class BlockingDisconnectClient(ProbeClient):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            self.is_connected = False
            disconnect_entered.set()
            await release_disconnect.wait()

    transport = BlockingDisconnectClient([])
    replacement = cast(client_module.BleakClient, ProbeClient([]))
    reservation = client_module._ProbeTransportLease(
        owner_kind="runtime",
        client=transport,  # type: ignore[arg-type]
    )
    runtime._runtime_transport_reservation = reservation
    client_module._probe_transport_leases(
        hass,  # type: ignore[arg-type]
        create=True,
    )["AA:BB:CC:DD:EE:FF"] = reservation
    disconnect_task = asyncio.create_task(runtime._disconnect_client())
    try:
        await asyncio.wait_for(disconnect_entered.wait(), timeout=0.5)
        reservation.client = replacement
        release_disconnect.set()
        await asyncio.wait_for(disconnect_task, timeout=1.0)
        assert transport.disconnect_calls == 1
        assert reservation.client is replacement
        assert reservation.unresolved
        assert not reservation.release_confirmed
    finally:
        release_disconnect.set()
        if not disconnect_task.done():
            await asyncio.wait_for(
                asyncio.gather(disconnect_task, return_exceptions=True), timeout=1.0
            )
