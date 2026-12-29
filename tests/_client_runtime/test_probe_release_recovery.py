"""Probe reservation recovery after transport release failures."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, cast

import pytest
from bleak import BleakClient
from bleak.exc import BleakError
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.device_client.models import (
    ProbeTransportOwnershipError,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.device_client.probe_cleanup import (
    disconnect_probe_client,
)
from custom_components.allpowers_ble.device_client.transport_release import (
    TransportReleaseState,
)
from tests._client_runtime.client_runtime_probe_support import (
    ProbeClientWithStopNotify,
)
from tests.ha_stubs import FakeDevice
from tests.helpers import FakeHass


class RemoteOwnedProbeClient(ProbeClientWithStopNotify):
    """Probe fake with a remote-ownership oracle independent of local state."""

    def __init__(
        self,
        frames: list[bytes],
        *,
        disconnect: Callable[[RemoteOwnedProbeClient], Any] | None = None,
        lose_link_after_read: bool = False,
    ) -> None:
        super().__init__(frames)
        self.remote_owned = True
        self.disconnect_behavior = disconnect
        self.lose_link_after_read = lose_link_after_read

    async def write_gatt_char(
        self,
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        await super().write_gatt_char(characteristic, data, response=response)
        if self.lose_link_after_read:
            self.is_connected = False
            self.remote_owned = False

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        if self.disconnect_behavior is not None:
            await self.disconnect_behavior(self)
            return
        self.is_connected = False
        self.remote_owned = False


class ProbeHarness:
    """Run public probes while checking that connector calls never overlap."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        transports: list[RemoteOwnedProbeClient],
    ) -> None:
        self.hass = FakeHass()
        self.transports = transports
        self.connect_calls = 0
        self.active_remote: RemoteOwnedProbeClient | None = None

        async def establish(*args: Any, **kwargs: Any) -> RemoteOwnedProbeClient:
            del args, kwargs
            assert self.active_remote is None or not self.active_remote.remote_owned
            self.connect_calls += 1
            transport = self.transports.pop(0)
            self.active_remote = transport
            return transport

        monkeypatch.setattr(client_module, "establish_connection", establish)
        monkeypatch.setattr(
            client_module.bluetooth,
            "async_ble_device_from_address",
            lambda *args, **kwargs: FakeDevice(),
        )

    async def probe(self) -> object:
        return await client_module.async_probe_device(
            self.hass,  # type: ignore[arg-type]
            address="aa:bb:cc:dd:ee:ff",
            advertised_name="ALLPOWERS R600",
            timeout=0.1,
        )


@pytest.mark.asyncio
async def test_two_clean_probes_never_overlap(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    harness = ProbeHarness(
        monkeypatch,
        [
            RemoteOwnedProbeClient([status_frame]),
            RemoteOwnedProbeClient([status_frame]),
        ],
    )

    await harness.probe()
    await harness.probe()

    assert harness.connect_calls == 2
    assert harness.active_remote is not None
    assert not harness.active_remote.remote_owned


@pytest.mark.asyncio
async def test_disconnected_bleak_error_uses_frozen_release_evidence(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    first = RemoteOwnedProbeClient([status_frame], lose_link_after_read=True)

    async def disconnected_bleak_error(client: RemoteOwnedProbeClient) -> None:
        client.is_connected = False
        client.remote_owned = False
        raise BleakError("link already lost")

    first.disconnect_behavior = disconnected_bleak_error
    harness = ProbeHarness(
        monkeypatch,
        [first, RemoteOwnedProbeClient([status_frame])],
    )

    await harness.probe()
    await harness.probe()

    assert harness.connect_calls == 2
    assert first.disconnect_calls == 1


@pytest.mark.asyncio
async def test_failed_release_recovery_succeeds_before_next_connection(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    first = RemoteOwnedProbeClient([status_frame])
    calls = 0

    async def fails_then_releases(client: RemoteOwnedProbeClient) -> None:
        nonlocal calls
        calls += 1
        client.is_connected = False
        if calls == 1:
            raise BleakError("ambiguous release")
        client.remote_owned = False

    first.disconnect_behavior = fails_then_releases
    harness = ProbeHarness(
        monkeypatch,
        [first, RemoteOwnedProbeClient([status_frame])],
    )

    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()
    await harness.probe()

    assert calls == 2
    assert harness.connect_calls == 2


@pytest.mark.asyncio
async def test_active_link_bleak_error_cannot_be_retried_as_confirmed(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    first = RemoteOwnedProbeClient([status_frame])
    calls = 0

    async def uncertain_release(client: RemoteOwnedProbeClient) -> None:
        nonlocal calls
        calls += 1
        client.is_connected = False
        raise BleakError("release failed")

    first.disconnect_behavior = uncertain_release
    harness = ProbeHarness(monkeypatch, [first])

    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()
    for _ in range(2):
        with pytest.raises(ProbeTransportOwnershipError):
            await harness.probe()

    assert calls == 3
    assert harness.connect_calls == 1


@pytest.mark.asyncio
async def test_unconfirmed_runtime_lease_is_not_recovered_by_probe(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    harness = ProbeHarness(monkeypatch, [])
    transport = RemoteOwnedProbeClient([status_frame])
    reservation = client_module._ProbeTransportLease(
        client=cast(BleakClient, transport),
        owner_kind="runtime",
        unresolved=True,
    )
    client_module._probe_transport_leases(
        cast(HomeAssistant, harness.hass), create=True
    )["AA:BB:CC:DD:EE:FF"] = reservation

    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()

    assert transport.disconnect_calls == 0
    assert harness.connect_calls == 0


@pytest.mark.asyncio
async def test_disconnect_rejects_evidence_from_another_client(
    status_frame: bytes,
) -> None:
    client = RemoteOwnedProbeClient([status_frame])
    other = RemoteOwnedProbeClient([status_frame])
    release_state = TransportReleaseState(cast(BleakClient, other))

    with pytest.raises(ProbeTransportOwnershipError):
        await disconnect_probe_client(
            cast(BleakClient, client),
            release_state,
            timeout=0.1,
            track_task=lambda _task: None,
        )

    assert client.disconnect_calls == 0


def test_probe_release_state_provider_reuses_same_clients_evidence(
    status_frame: bytes,
) -> None:
    reservation = client_module._ProbeTransportLease()
    transport = cast(BleakClient, RemoteOwnedProbeClient([status_frame]))

    first = client_module._probe_release_state(reservation, transport)

    assert client_module._probe_release_state(reservation, transport) is first


@pytest.mark.asyncio
async def test_runtime_connector_recovers_probe_lease_before_connecting(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    first = RemoteOwnedProbeClient([status_frame])
    calls = 0

    async def fails_once(client: RemoteOwnedProbeClient) -> None:
        nonlocal calls
        calls += 1
        client.is_connected = False
        if calls == 1:
            raise BleakError("first release failed")
        client.remote_owned = False

    first.disconnect_behavior = fails_once
    harness = ProbeHarness(monkeypatch, [first])
    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()

    runtime_transport = RemoteOwnedProbeClient([status_frame])
    runtime_connects = 0

    async def runtime_establish(*args: Any, **kwargs: Any) -> RemoteOwnedProbeClient:
        nonlocal runtime_connects
        del args, kwargs
        assert not first.remote_owned
        runtime_connects += 1
        return runtime_transport

    monkeypatch.setattr(client_module, "establish_connection", runtime_establish)
    runtime = client_module.AllpowersBLEClient(
        hass=harness.hass,  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    monkeypatch.setattr(runtime, "_fresh_ble_device", lambda: FakeDevice())

    await runtime._connect_once()

    assert calls == 2
    assert runtime_connects == 1
    assert runtime._runtime_transport_reservation is not None
    assert runtime._runtime_transport_reservation.owner_kind == "runtime"


@pytest.mark.asyncio
async def test_active_link_bleak_error_then_successful_release_recovers(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    first = RemoteOwnedProbeClient([status_frame])
    calls = 0

    async def fails_once(client: RemoteOwnedProbeClient) -> None:
        nonlocal calls
        calls += 1
        client.is_connected = False
        if calls == 1:
            raise BleakError("first release failed")
        client.remote_owned = False

    first.disconnect_behavior = fails_once
    harness = ProbeHarness(monkeypatch, [first, RemoteOwnedProbeClient([status_frame])])

    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()
    await harness.probe()

    assert calls == 2
    assert harness.connect_calls == 2


@pytest.mark.asyncio
async def test_runtime_error_with_down_link_remains_unconfirmed(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    first = RemoteOwnedProbeClient([status_frame], lose_link_after_read=True)
    calls = 0

    async def runtime_failure(client: RemoteOwnedProbeClient) -> None:
        nonlocal calls
        calls += 1
        client.is_connected = False
        raise RuntimeError("unclassified release failure")

    first.disconnect_behavior = runtime_failure
    harness = ProbeHarness(monkeypatch, [first])

    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()
    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()

    assert calls == 2
    assert harness.connect_calls == 1


@pytest.mark.asyncio
async def test_timed_out_release_stays_reserved_until_late_task_finishes(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)
    entered = asyncio.Event()
    finish = asyncio.Event()
    finished = asyncio.Event()
    first = RemoteOwnedProbeClient([status_frame])
    calls = 0

    async def delayed_release(client: RemoteOwnedProbeClient) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            client.is_connected = False
            entered.set()
            try:
                await finish.wait()
            except asyncio.CancelledError:
                await finish.wait()
            client.remote_owned = False
            finished.set()
            return
        client.is_connected = False
        client.remote_owned = False

    first.disconnect_behavior = delayed_release
    harness = ProbeHarness(monkeypatch, [first, RemoteOwnedProbeClient([status_frame])])

    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()
    await asyncio.wait_for(entered.wait(), timeout=1)
    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()
    assert calls == 1
    assert harness.connect_calls == 1

    finish.set()
    await asyncio.wait_for(finished.wait(), timeout=1)
    await harness.probe()

    assert calls == 2
    assert harness.connect_calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("link_lost_before_first_attempt", [False, True])
async def test_timeout_then_bleak_error_uses_original_link_evidence(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    link_lost_before_first_attempt: bool,
) -> None:
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)
    entered = asyncio.Event()
    finish = asyncio.Event()
    late_error_finished = asyncio.Event()
    first = RemoteOwnedProbeClient(
        [status_frame], lose_link_after_read=link_lost_before_first_attempt
    )
    calls = 0

    async def delayed_bleak_error(client: RemoteOwnedProbeClient) -> None:
        nonlocal calls
        calls += 1
        client.is_connected = False
        if calls == 1:
            entered.set()
            try:
                await finish.wait()
            except asyncio.CancelledError:
                await finish.wait()
            late_error_finished.set()
        raise BleakError("release remains uncertain")

    first.disconnect_behavior = delayed_bleak_error
    transports = [first]
    if link_lost_before_first_attempt:
        transports.append(RemoteOwnedProbeClient([status_frame]))
    harness = ProbeHarness(monkeypatch, transports)

    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()
    await asyncio.wait_for(entered.wait(), timeout=1)
    finish.set()
    await asyncio.wait_for(late_error_finished.wait(), timeout=1)
    if link_lost_before_first_attempt:
        await harness.probe()
        assert harness.connect_calls == 2
    else:
        with pytest.raises(ProbeTransportOwnershipError):
            await harness.probe()
        assert harness.connect_calls == 1

    assert calls == 2


@pytest.mark.asyncio
async def test_stop_notify_pending_blocks_disconnect_then_recovers(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)
    entered = asyncio.Event()
    finish = asyncio.Event()
    finished = asyncio.Event()

    class DelayedStopClient(RemoteOwnedProbeClient):
        async def stop_notify(self, characteristic: object) -> None:
            del characteristic
            self.stop_notify_calls += 1
            self.is_connected = False
            self.remote_owned = False
            entered.set()
            try:
                await finish.wait()
            except asyncio.CancelledError:
                await finish.wait()
            finished.set()

    first = DelayedStopClient([status_frame])
    harness = ProbeHarness(monkeypatch, [first, RemoteOwnedProbeClient([status_frame])])

    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()
    await asyncio.wait_for(entered.wait(), timeout=1)
    assert first.disconnect_calls == 0
    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()
    assert first.disconnect_calls == 0
    assert harness.connect_calls == 1

    finish.set()
    await asyncio.wait_for(finished.wait(), timeout=1)
    await harness.probe()

    assert first.disconnect_calls == 1
    assert harness.connect_calls == 2


@pytest.mark.asyncio
async def test_simultaneous_recovery_requests_do_one_release_and_one_probe(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    entered = asyncio.Event()
    finish = asyncio.Event()
    first = RemoteOwnedProbeClient([status_frame])
    calls = 0

    async def gated_recovery(client: RemoteOwnedProbeClient) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            client.is_connected = False
            raise BleakError("initial release failed")
        entered.set()
        await finish.wait()
        client.remote_owned = False
        client.is_connected = False

    first.disconnect_behavior = gated_recovery
    harness = ProbeHarness(monkeypatch, [first, RemoteOwnedProbeClient([status_frame])])

    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()
    winner = asyncio.create_task(harness.probe())
    await asyncio.wait_for(entered.wait(), timeout=1)
    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()
    finish.set()
    await winner

    assert calls == 2
    assert harness.connect_calls == 2


@pytest.mark.asyncio
async def test_cancelled_probe_joins_successful_cleanup_before_next_probe(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    entered = asyncio.Event()
    finish = asyncio.Event()
    first = RemoteOwnedProbeClient([status_frame])

    async def gated_success(client: RemoteOwnedProbeClient) -> None:
        entered.set()
        await finish.wait()
        client.is_connected = False
        client.remote_owned = False

    first.disconnect_behavior = gated_success
    harness = ProbeHarness(monkeypatch, [first, RemoteOwnedProbeClient([status_frame])])
    pending_probe = asyncio.create_task(harness.probe())
    await asyncio.wait_for(entered.wait(), timeout=1)
    pending_probe.cancel()
    finish.set()

    with pytest.raises(asyncio.CancelledError):
        await pending_probe
    await harness.probe()

    assert first.disconnect_calls == 1
    assert harness.connect_calls == 2


@pytest.mark.asyncio
async def test_cancelled_disconnect_task_keeps_original_release_evidence(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    entered = asyncio.Event()
    first = RemoteOwnedProbeClient([status_frame])
    calls = 0

    async def cancellation_becomes_bleak_error(
        client: RemoteOwnedProbeClient,
    ) -> None:
        nonlocal calls
        calls += 1
        client.is_connected = False
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise BleakError("disconnect task was cancelled") from None

    first.disconnect_behavior = cancellation_becomes_bleak_error
    harness = ProbeHarness(monkeypatch, [first])
    probe_task = asyncio.create_task(harness.probe())
    await asyncio.wait_for(entered.wait(), timeout=1)
    lease = client_module._probe_transport_leases(cast(HomeAssistant, harness.hass))[
        "AA:BB:CC:DD:EE:FF"
    ]
    assert lease.pending_tasks
    lease.pending_tasks[0].cancel()

    with pytest.raises(ProbeTransportOwnershipError):
        await probe_task
    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()

    assert calls == 2
    assert harness.connect_calls == 1


@pytest.mark.asyncio
async def test_cancelling_recovery_requester_leaves_recovery_and_evidence_owned(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    recovery_entered = asyncio.Event()
    finish_recovery = asyncio.Event()
    recovery_finished = asyncio.Event()
    first = RemoteOwnedProbeClient([status_frame])
    calls = 0

    async def gated_uncertain_release(client: RemoteOwnedProbeClient) -> None:
        nonlocal calls
        calls += 1
        client.is_connected = False
        if calls == 1:
            raise BleakError("first release failed")
        if calls == 2:
            recovery_entered.set()
            await finish_recovery.wait()
            recovery_finished.set()
        raise BleakError("frozen active-link evidence remains uncertain")

    first.disconnect_behavior = gated_uncertain_release
    harness = ProbeHarness(monkeypatch, [first])
    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()

    requester = asyncio.create_task(harness.probe())
    await asyncio.wait_for(recovery_entered.wait(), timeout=1)
    requester.cancel()
    with pytest.raises(asyncio.CancelledError):
        await requester
    finish_recovery.set()
    await asyncio.wait_for(recovery_finished.wait(), timeout=1)
    recovery_tasks = tuple(
        lease_task
        for lease_task in client_module._probe_transport_leases(
            cast(HomeAssistant, harness.hass)
        )["AA:BB:CC:DD:EE:FF"].pending_tasks
    )
    if recovery_tasks:
        await asyncio.gather(*recovery_tasks, return_exceptions=True)

    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()

    assert calls == 3
    assert harness.connect_calls == 1


@pytest.mark.asyncio
async def test_cancelled_recovery_worker_releases_its_task_ownership(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    recovery_entered = asyncio.Event()
    first = RemoteOwnedProbeClient([status_frame])
    calls = 0

    async def cancelable_recovery(client: RemoteOwnedProbeClient) -> None:
        nonlocal calls
        calls += 1
        client.is_connected = False
        if calls == 1:
            raise BleakError("initial release failed")
        if calls == 2:
            recovery_entered.set()
            await asyncio.Event().wait()
        client.remote_owned = False

    first.disconnect_behavior = cancelable_recovery
    harness = ProbeHarness(monkeypatch, [first, RemoteOwnedProbeClient([status_frame])])
    with pytest.raises(ProbeTransportOwnershipError):
        await harness.probe()

    requester = asyncio.create_task(harness.probe())
    await asyncio.wait_for(recovery_entered.wait(), timeout=1)
    lease = client_module._probe_transport_leases(cast(HomeAssistant, harness.hass))[
        "AA:BB:CC:DD:EE:FF"
    ]
    recovery_worker, *disconnect_tasks = lease.pending_tasks
    recovery_worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await requester
    if disconnect_tasks:
        await asyncio.gather(*disconnect_tasks, return_exceptions=True)

    await harness.probe()

    assert calls == 3
    assert harness.connect_calls == 2
