"""Real Home Assistant runtime and config-flow transport ownership races."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from bleak.backends.device import BLEDevice
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests._client_runtime.client_runtime_probe_support import ProbeClientWithStopNotify
from tests._client_runtime.support import AutoStatusClient

pytestmark = pytest.mark.homeassistant

ADDRESS = "AA:BB:CC:DD:EE:FF"


@pytest.mark.asyncio
async def test_real_runtime_retries_probe_contention_without_terminal_failure(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    status_frame: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ordinary probe cannot consume the runtime's unexpected-failure budget."""
    del enable_custom_integrations
    probe_entered = asyncio.Event()
    release_probe = asyncio.Event()
    connector_calls = 0
    runtime_fake = AutoStatusClient(status_frame)
    probe_fake = ProbeClientWithStopNotify([status_frame])

    async def establish(*args: Any, **kwargs: Any) -> Any:
        nonlocal connector_calls
        del kwargs
        connector_calls += 1
        if connector_calls == 1:
            probe_entered.set()
            await release_probe.wait()
            return probe_fake
        return runtime_fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda _hass, address, **_kwargs: BLEDevice(address, "ALLPOWERS R600", {}),
    )
    runtime = client_module.AllpowersBLEClient(
        hass=hass,
        address=ADDRESS,
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(reconnect_max_delay=1),
    )
    monkeypatch.setattr(runtime, "_retry_delay_with_jitter", lambda _delay: 0.5)
    probe_task = asyncio.create_task(
        client_module.async_probe_device(
            hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            timeout=10.0,
        )
    )
    runtime_started = False
    try:
        await asyncio.wait_for(probe_entered.wait(), timeout=0.5)
        await runtime.async_start()
        runtime_started = True

        # Exceed the original three-attempt recovery window (1 s + 2 s).
        await asyncio.sleep(3.2)
        assert runtime._runtime_failure_count == 0
        assert runtime.runtime_failure_reason is None
        assert runtime._connection_task is not None
        assert not runtime._connection_task.done()
        assert connector_calls == 1

        release_probe.set()
        await probe_task
        await runtime.async_wait_ready(timeout=2.0)
        assert runtime.snapshot().status is not None
        assert connector_calls == 2
        assert runtime._runtime_failure_count == 0
    finally:
        release_probe.set()
        if not probe_task.done():
            probe_task.cancel()
            await asyncio.gather(probe_task, return_exceptions=True)
        if runtime_started:
            await runtime.async_stop()


@pytest.mark.asyncio
async def test_real_runtime_acquisition_excludes_probe_both_directions(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    status_frame: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A runtime owns the address from establishment through session teardown."""
    del enable_custom_integrations
    runtime_entered = asyncio.Event()
    release_runtime = asyncio.Event()
    disconnect_started = asyncio.Event()
    release_disconnect = asyncio.Event()
    connector_calls = 0

    class DisconnectBarrierClient(AutoStatusClient):
        async def disconnect(self) -> None:
            self.is_connected = False
            disconnect_started.set()
            await release_disconnect.wait()
            await super().disconnect()

    runtime_fake = DisconnectBarrierClient(status_frame)
    probe_fake = ProbeClientWithStopNotify([status_frame])

    async def establish(*args: Any, **kwargs: Any) -> Any:
        nonlocal connector_calls
        del kwargs
        connector_calls += 1
        if connector_calls == 1:
            runtime_entered.set()
            await release_runtime.wait()
            return runtime_fake
        return probe_fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda _hass, address, **_kwargs: BLEDevice(address, "ALLPOWERS R600", {}),
    )
    runtime = client_module.AllpowersBLEClient(
        hass=hass,
        address=ADDRESS,
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    runtime_started = False
    try:
        await runtime.async_start()
        runtime_started = True
        await asyncio.wait_for(runtime_entered.wait(), timeout=0.5)

        with pytest.raises(client_module.ProbeTransportBusyError):
            await client_module.async_probe_device(
                hass,
                address=ADDRESS,
                advertised_name="ALLPOWERS R600",
                timeout=1.0,
            )
        assert connector_calls == 1

        release_runtime.set()
        await runtime.async_wait_ready(timeout=2.0)
        with pytest.raises(client_module.ProbeTransportBusyError):
            await client_module.async_probe_device(
                hass,
                address=ADDRESS,
                advertised_name="ALLPOWERS R600",
                timeout=1.0,
            )
        assert runtime.snapshot().status is not None
        assert connector_calls == 1

        stop_task = asyncio.create_task(runtime.async_stop())
        await asyncio.wait_for(disconnect_started.wait(), timeout=0.5)
        original_lease = hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY][ADDRESS]
        with pytest.raises(client_module.ProbeTransportBusyError):
            await client_module.async_probe_device(
                hass,
                address=ADDRESS,
                advertised_name="ALLPOWERS R600",
                timeout=1.0,
            )
        assert connector_calls == 1
        assert (
            hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY][ADDRESS]
            is original_lease
        )

        release_disconnect.set()
        await stop_task
        runtime_started = False
        result = await client_module.async_probe_device(
            hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            timeout=1.0,
        )
        assert result.status.battery_percent == 73
        assert connector_calls == 2
    finally:
        release_runtime.set()
        release_disconnect.set()
        if runtime_started:
            await runtime.async_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fail_first_cleanup", "reconnect_during_handoff"),
    [(False, False), (False, True), (True, False)],
)
async def test_manual_reconnect_retains_pending_acquisition_until_late_client_cleanup(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    status_frame: bytes,
    monkeypatch: pytest.MonkeyPatch,
    fail_first_cleanup: bool,
    reconnect_during_handoff: bool,
) -> None:
    """The persistent supervisor recovers after late transport cleanup."""
    del enable_custom_integrations
    runtime_entered = asyncio.Event()
    release_runtime = asyncio.Event()
    late_cleanup_entered = asyncio.Event()
    release_late_cleanup = asyncio.Event()
    retry_cleanup_entered = asyncio.Event()
    release_retry_cleanup = asyncio.Event()
    second_reconnect_entered = asyncio.Event()
    second_reconnect_task: asyncio.Task[None] | None = None
    connector_calls = 0
    recovery_fake = AutoStatusClient(status_frame)
    probe_fake = ProbeClientWithStopNotify([status_frame])

    class LateDisconnectClient(AutoStatusClient):
        disconnect_calls = 0
        active_disconnects = 0
        max_concurrent_disconnects = 0

        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            self.active_disconnects += 1
            self.max_concurrent_disconnects = max(
                self.max_concurrent_disconnects, self.active_disconnects
            )
            self.is_connected = False
            try:
                if self.disconnect_calls == 1:
                    late_cleanup_entered.set()
                    await release_late_cleanup.wait()
                    if fail_first_cleanup:
                        raise RuntimeError("injected late cleanup failure")
                    return
                retry_cleanup_entered.set()
                await release_retry_cleanup.wait()
            finally:
                self.active_disconnects -= 1

    late_fake = LateDisconnectClient(status_frame)

    async def establish(*args: Any, **kwargs: Any) -> Any:
        nonlocal connector_calls
        del args, kwargs
        connector_calls += 1
        if connector_calls == 1:
            runtime_entered.set()
            await release_runtime.wait()
            return late_fake
        if connector_calls == 2:
            return recovery_fake
        return probe_fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda _hass, address, **_kwargs: BLEDevice(address, "ALLPOWERS R600", {}),
    )
    runtime = client_module.AllpowersBLEClient(
        hass=hass,
        address=ADDRESS,
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(reconnect_max_delay=0.1),
    )
    monkeypatch.setattr(runtime, "_retry_delay_with_jitter", lambda _delay: 0.0)
    await runtime.async_start()
    try:
        await asyncio.wait_for(runtime_entered.wait(), timeout=0.5)
        lease = hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY][ADDRESS]
        assert lease.acquisition_pending

        with pytest.raises(client_module.ProbeTransportBusyError):
            await client_module.async_probe_device(
                hass,
                address=ADDRESS.lower(),
                advertised_name="ALLPOWERS R600",
                timeout=1.0,
            )
        assert connector_calls == 1

        await runtime.async_reconnect("Reconnect requested by user")
        with pytest.raises(client_module.ProbeTransportBusyError):
            await client_module.async_probe_device(
                hass,
                address=ADDRESS.lower(),
                advertised_name="ALLPOWERS R600",
                timeout=1.0,
            )
        assert connector_calls == 1
        assert hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY][ADDRESS] is lease
        assert runtime._connection_task is not None
        assert not runtime._connection_task.done()

        if not fail_first_cleanup:
            original_disconnect_client = runtime._disconnect_client
            disconnect_requests = 0

            async def observe_disconnect(**kwargs: Any) -> None:
                nonlocal disconnect_requests
                disconnect_requests += 1
                if disconnect_requests == 1:
                    second_reconnect_entered.set()
                await original_disconnect_client(**kwargs)

            monkeypatch.setattr(runtime, "_disconnect_client", observe_disconnect)

        release_runtime.set()
        if reconnect_during_handoff:
            second_reconnect_task = asyncio.create_task(
                runtime.async_reconnect("Concurrent reconnect at handoff")
            )
            await asyncio.wait_for(second_reconnect_entered.wait(), timeout=0.5)
            await asyncio.wait_for(second_reconnect_task, timeout=0.5)
            await asyncio.wait_for(late_cleanup_entered.wait(), timeout=0.5)
            assert late_fake.max_concurrent_disconnects == 1
            assert late_fake.active_disconnects == 1
        else:
            await asyncio.wait_for(late_cleanup_entered.wait(), timeout=0.5)

        if not fail_first_cleanup and not reconnect_during_handoff:
            second_reconnect_task = asyncio.create_task(
                runtime.async_reconnect("Concurrent reconnect request")
            )
            await asyncio.wait_for(second_reconnect_entered.wait(), timeout=0.5)
            assert not second_reconnect_task.done()
            assert late_fake.disconnect_calls == 1

        with pytest.raises(client_module.ProbeTransportBusyError):
            await client_module.async_probe_device(
                hass,
                address=ADDRESS.lower(),
                advertised_name="ALLPOWERS R600",
                timeout=1.0,
            )
        assert connector_calls == 1
        assert late_fake.disconnect_calls == 1
        assert late_fake.max_concurrent_disconnects == 1
        assert late_fake.active_disconnects == 1
        assert hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY][ADDRESS] is lease
        assert lease.acquisition_pending

        release_late_cleanup.set()
        if second_reconnect_task is not None:
            await asyncio.wait_for(second_reconnect_task, timeout=1.0)
        if fail_first_cleanup:
            await asyncio.wait_for(retry_cleanup_entered.wait(), timeout=0.5)
            with pytest.raises(client_module.ProbeTransportOwnershipError):
                await client_module.async_probe_device(
                    hass,
                    address=ADDRESS.lower(),
                    advertised_name="ALLPOWERS R600",
                    timeout=1.0,
                )
            assert connector_calls == 1
            assert late_fake.disconnect_calls == 2
            release_retry_cleanup.set()

        await runtime.async_wait_ready(timeout=4.0)
        assert runtime._connection_task is not None
        assert not runtime._connection_task.done()
        assert recovery_fake.notify_started.is_set()
        assert recovery_fake.status_requests == 1
        assert late_fake.notification_callback is None
        assert late_fake.write_attempts == []
        assert late_fake.disconnect_calls == (2 if fail_first_cleanup else 1)
        assert connector_calls == 2
    finally:
        release_runtime.set()
        release_late_cleanup.set()
        release_retry_cleanup.set()
        if second_reconnect_task is not None and not second_reconnect_task.done():
            await asyncio.wait_for(
                asyncio.gather(second_reconnect_task, return_exceptions=True),
                timeout=1.0,
            )
        await asyncio.wait_for(runtime.async_stop(), timeout=2.0)


@pytest.mark.asyncio
async def test_runtime_cancellation_keeps_lease_until_connector_finishes(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    status_frame: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delayed connector cancellation cannot expose the address early."""
    del enable_custom_integrations
    connector_entered = asyncio.Event()
    cancellation_observed = asyncio.Event()
    release_cancellation = asyncio.Event()
    connector_calls = 0
    probe_fake = ProbeClientWithStopNotify([status_frame])

    async def establish(*args: Any, **kwargs: Any) -> Any:
        nonlocal connector_calls
        del args, kwargs
        connector_calls += 1
        if connector_calls == 1:
            connector_entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancellation_observed.set()
                await release_cancellation.wait()
                raise
        return probe_fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda _hass, address, **_kwargs: BLEDevice(address, "ALLPOWERS R600", {}),
    )
    runtime = client_module.AllpowersBLEClient(
        hass=hass,
        address=ADDRESS,
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    await runtime.async_start()
    stop_task: asyncio.Task[None] | None = None
    try:
        await asyncio.wait_for(connector_entered.wait(), timeout=0.5)
        lease = hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY][ADDRESS]
        assert lease.acquisition_pending

        stop_task = asyncio.create_task(runtime.async_stop())
        await asyncio.wait_for(cancellation_observed.wait(), timeout=0.5)
        assert not stop_task.done()
        assert not release_cancellation.is_set()
        with pytest.raises(client_module.ProbeTransportBusyError):
            await client_module.async_probe_device(
                hass,
                address=ADDRESS,
                advertised_name="ALLPOWERS R600",
                timeout=1.0,
            )
        assert connector_calls == 1
        assert hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY][ADDRESS] is lease

        release_cancellation.set()
        await asyncio.wait_for(stop_task, timeout=1.0)
        assert runtime.snapshot().connection_failure is None
        result = await client_module.async_probe_device(
            hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            timeout=1.0,
        )
        assert result.status.battery_percent == 73
        assert connector_calls == 2
    finally:
        release_cancellation.set()
        if stop_task is None:
            await asyncio.wait_for(runtime.async_stop(), timeout=1.0)
        elif not stop_task.done():
            await asyncio.wait_for(stop_task, timeout=1.0)


@pytest.mark.asyncio
async def test_runtime_connector_failure_releases_address_for_probe(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    status_frame: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A conclusively failed acquisition leaves no address owner behind."""
    del enable_custom_integrations
    connector_calls = 0
    probe_fake = ProbeClientWithStopNotify([status_frame])

    async def establish(*args: Any, **kwargs: Any) -> Any:
        nonlocal connector_calls
        del args, kwargs
        connector_calls += 1
        if connector_calls == 1:
            raise RuntimeError("injected connector failure")
        return probe_fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda _hass, address, **_kwargs: BLEDevice(address, "ALLPOWERS R600", {}),
    )
    runtime = client_module.AllpowersBLEClient(
        hass=hass,
        address=ADDRESS,
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )

    with pytest.raises(RuntimeError, match="injected connector failure"):
        await runtime._connect_once()
    assert ADDRESS not in hass.data.get(client_module._PROBE_TRANSPORT_LEASES_KEY, {})

    result = await client_module.async_probe_device(
        hass,
        address=ADDRESS,
        advertised_name="ALLPOWERS R600",
        timeout=1.0,
    )
    assert result.status.battery_percent == 73
    assert connector_calls == 2


def test_stale_runtime_release_preserves_replacement_lease(
    hass: HomeAssistant,
) -> None:
    """A completed old owner cannot release a replacement reservation."""
    old_lease = client_module._reserve_probe_transport(
        hass, ADDRESS, owner_kind="runtime"
    )
    old_lease.release_confirmed = True
    runtime = client_module.AllpowersBLEClient(
        hass=hass,
        address=ADDRESS,
        advertised_name="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    runtime._runtime_transport_reservation = old_lease

    leases = hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY]
    del leases[ADDRESS]
    replacement = client_module._reserve_probe_transport(
        hass, ADDRESS, owner_kind="runtime"
    )
    runtime._release_runtime_transport_reservation()

    assert leases[ADDRESS] is replacement


@pytest.mark.asyncio
async def test_runtime_disconnect_failure_retains_lease_until_confirmed_cleanup(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    status_frame: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A false connection flag cannot reclaim an owner after disconnect fails."""
    del enable_custom_integrations
    connector_calls = 0
    probe_fake = ProbeClientWithStopNotify([status_frame])

    class FirstDisconnectFailsClient(AutoStatusClient):
        failures_remaining = 1

        async def disconnect(self) -> None:
            if self.failures_remaining:
                self.failures_remaining -= 1
                self.is_connected = False
                raise RuntimeError("injected disconnect teardown failure")
            await super().disconnect()

    runtime_fake = FirstDisconnectFailsClient(status_frame)

    async def establish(*args: Any, **kwargs: Any) -> Any:
        nonlocal connector_calls
        del args, kwargs
        connector_calls += 1
        return runtime_fake if connector_calls == 1 else probe_fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda _hass, address, **_kwargs: BLEDevice(address, "ALLPOWERS R600", {}),
    )
    runtime = client_module.AllpowersBLEClient(
        hass=hass,
        address=ADDRESS,
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    await runtime._connect_once()
    lease = hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY][ADDRESS]

    with pytest.raises(RuntimeError, match="injected disconnect teardown failure"):
        await runtime._disconnect_client()
    await asyncio.sleep(0)

    assert not runtime_fake.is_connected
    assert lease.unresolved
    assert not lease.release_confirmed
    with pytest.raises(client_module.ProbeTransportOwnershipError):
        await client_module.async_probe_device(
            hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            timeout=1.0,
        )
    assert connector_calls == 1
    assert hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY][ADDRESS] is lease

    await runtime._disconnect_client()
    assert lease.release_confirmed
    assert ADDRESS not in hass.data.get(client_module._PROBE_TRANSPORT_LEASES_KEY, {})

    result = await client_module.async_probe_device(
        hass,
        address=ADDRESS,
        advertised_name="ALLPOWERS R600",
        timeout=1.0,
    )
    assert result.status.battery_percent == 73
    assert connector_calls == 2
