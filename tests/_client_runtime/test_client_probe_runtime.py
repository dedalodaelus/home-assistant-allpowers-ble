"""Focused tests for the active config-flow BLE probe contract."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.device_client import probe as probe_module
from custom_components.allpowers_ble.client import (
    DeviceNotFoundError,
    ProbeConnectionTimeoutError,
    ProbeGattValidationError,
    ProbeNotificationSetupError,
    UnsupportedDeviceError,
)
from tests._client_runtime.client_runtime_probe_support import (
    ProbeClient,
    ProbeClientWithStopNotify,
    Services,
    _probe_for_cleanup_test,
)
from tests.ha_stubs import FakeBleakError, FakeCharacteristic, FakeClient, FakeDevice
from tests.helpers import FakeHass


@pytest.mark.asyncio
async def test_probe_success_and_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    fake = ProbeClient([settings_frame, status_frame])

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args
        callback = kwargs["ble_device_callback"]
        monkeypatch.setattr(
            client_module.bluetooth,
            "async_ble_device_from_address",
            lambda *args, **kwargs: None,
        )
        assert isinstance(callback(), FakeDevice)
        monkeypatch.setattr(
            client_module.bluetooth,
            "async_ble_device_from_address",
            lambda *args, **kwargs: FakeDevice(),
        )
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    result = await client_module.async_probe_device(
        FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        timeout=0.1,
    )
    assert result.status.battery_percent == 73
    assert result.settings is not None
    assert result.model_support.verified

    mixed = ProbeClient([notification_builder(0x35, b"ProbeName"), status_frame])

    async def establish_mixed(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return mixed

    monkeypatch.setattr(client_module, "establish_connection", establish_mixed)
    result = await client_module.async_probe_device(
        FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        timeout=0.1,
    )
    assert result.status.battery_percent == 73
    assert not result.model_support.verified
    assert result.model_support.classification == "experimental_read_only"
    assert fake.disconnect_calls == 1

    tolerant = ProbeClient([status_frame], disconnect_error=FakeBleakError("bye"))

    async def establish_tolerant(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return tolerant

    monkeypatch.setattr(client_module, "establish_connection", establish_tolerant)
    hass = FakeHass()
    with pytest.raises(client_module.ProbeTransportOwnershipError):
        await client_module.async_probe_device(
            hass,  # type: ignore[arg-type]
            address="aa:bb:cc:dd:ee:ff",
            advertised_name="ALLPOWERS R600",
            timeout=0.1,
        )
    assert tolerant.is_connected
    assert (
        hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY]["AA:BB:CC:DD:EE:FF"].client
        is tolerant
    )

    async def must_not_establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        pytest.fail("a second probe must not acquire an unresolved transport")

    monkeypatch.setattr(client_module, "establish_connection", must_not_establish)
    with pytest.raises(client_module.ProbeTransportOwnershipError):
        await client_module.async_probe_device(
            hass,  # type: ignore[arg-type]
            address="aa:bb:cc:dd:ee:ff",
            advertised_name="ALLPOWERS R600",
            timeout=0.1,
        )


def test_probe_transport_registry_rejects_invalid_state() -> None:
    hass = FakeHass()
    hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY] = []

    with pytest.raises(RuntimeError, match="Invalid temporary probe transport lease"):
        client_module._probe_transport_leases(hass)  # type: ignore[arg-type]


@pytest.mark.parametrize("keep_other_lease", [False, True])
def test_probe_clears_released_transport_lease(
    keep_other_lease: bool,
) -> None:
    hass = FakeHass()
    disconnected = ProbeClient([])
    disconnected.is_connected = False
    leases = {
        "AA:BB:CC:DD:EE:FF": client_module._ProbeTransportLease(
            client=disconnected,  # type: ignore[arg-type]
            pending_tasks=(),
            unresolved=True,
            release_confirmed=True,
        )
    }
    if keep_other_lease:
        leases["11:22:33:44:55:66"] = client_module._ProbeTransportLease(
            client=ProbeClient([]),  # type: ignore[arg-type]
            pending_tasks=(),
        )
    hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY] = leases

    client_module._ensure_probe_transport_available(
        hass,  # type: ignore[arg-type]
        "aa:bb:cc:dd:ee:ff",
    )

    if keep_other_lease:
        assert hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY] == {
            "11:22:33:44:55:66": leases["11:22:33:44:55:66"]
        }
    else:
        assert client_module._PROBE_TRANSPORT_LEASES_KEY not in hass.data


@pytest.mark.asyncio
async def test_probe_reservation_release_and_owner_guards() -> None:
    hass = FakeHass()
    address = "AA:BB:CC:DD:EE:FF"
    reservation = client_module._reserve_probe_transport(hass, address)  # type: ignore[arg-type]
    leases = hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY]
    connected = ProbeClient([])

    with pytest.raises(client_module.ProbeTransportOwnershipError):
        client_module._retain_probe_transport(
            hass,  # type: ignore[arg-type]
            address,
            client_module._ProbeTransportLease(),
            connected,  # type: ignore[arg-type]
            (),
        )
    reservation.client = ProbeClient([])  # type: ignore[assignment]
    with pytest.raises(client_module.ProbeTransportOwnershipError):
        client_module._track_probe_cleanup_task(
            reservation,
            connected,  # type: ignore[arg-type]
            asyncio.current_task(),  # type: ignore[arg-type]
        )

    reservation.client = connected  # type: ignore[assignment]
    client_module._release_probe_transport_reservation(hass, address, reservation)  # type: ignore[arg-type]
    assert leases[address] is reservation

    reservation.client = None
    pending = asyncio.create_task(asyncio.sleep(0.01))
    reservation.pending_tasks = (pending,)
    client_module._release_probe_transport_reservation(hass, address, reservation)  # type: ignore[arg-type]
    assert leases[address] is reservation
    await pending

    other = client_module._ProbeTransportLease(client=connected)  # type: ignore[arg-type]
    leases["11:22:33:44:55:66"] = other
    client_module._release_probe_transport_reservation(hass, address, reservation)  # type: ignore[arg-type]
    assert address not in leases
    assert leases["11:22:33:44:55:66"] is other

    replacement = client_module._ProbeTransportLease()
    leases[address] = replacement
    client_module._release_probe_transport_reservation(hass, address, reservation)  # type: ignore[arg-type]
    assert leases[address] is replacement


@pytest.mark.asyncio
async def test_probe_without_observer_skips_route_provider_and_disconnects(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    fake = ProbeClient([status_frame])

    def fail_route_provider(_client: object) -> object:
        pytest.fail("observer-free probe inspected BLE route")

    monkeypatch.setattr(client_module, "connected_route", fail_route_provider)

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    result = await client_module.async_probe_device(
        FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        timeout=0.1,
    )

    assert result.status.battery_percent == 73
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_with_observer_reports_connected_route(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    fake = ProbeClient([status_frame])
    route = client_module.ConnectedRoute(evidence="no_ha_wrapper")
    observer = Mock()
    observer.new_transaction_id.return_value = "probe-transaction"
    monkeypatch.setattr(client_module, "connected_route", lambda _client: route)

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    result = await client_module.async_probe_device(
        FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        timeout=0.1,
        observer=observer,
    )

    assert result.status.battery_percent == 73
    observer.route_connected.assert_called_once_with(1, route)
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("notify_properties", "write_properties", "response"),
    [
        (("notify",), ("write",), True),
        (("indicate",), ("write-without-response",), False),
        (("notify", "indicate"), ("write", "write-without-response"), True),
    ],
)
async def test_probe_status_uses_discovered_write_mode(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    notify_properties: tuple[str, ...],
    write_properties: tuple[str, ...],
    response: bool,
) -> None:
    fake = ProbeClient([status_frame])
    fake.services = Services(
        notify_properties=notify_properties,
        write_properties=write_properties,
    )

    result = await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)

    assert result.status.battery_percent == 73
    assert fake.write_responses == [response]
    assert fake.disconnect_calls == 1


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
async def test_probe_rejects_invalid_gatt_properties_before_io(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    properties: tuple[str, ...],
) -> None:
    class RecordingProbeClient(ProbeClientWithStopNotify):
        def __init__(self) -> None:
            super().__init__([])
            self.notify_target: object | None = None
            self.write_target: object | None = None

        async def start_notify(self, characteristic: object, callback: Any) -> None:
            self.notify_target = characteristic
            await super().start_notify(characteristic, callback)

        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            self.write_target = characteristic
            await super().write_gatt_char(characteristic, data, response=response)

    fake = RecordingProbeClient()
    fake.services = Services()
    getattr(fake.services, kind).properties = list(properties)

    try:
        with pytest.raises(
            ProbeGattValidationError, match=f"fff{1 if kind == 'notify' else 2}"
        ):
            await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)
    finally:
        assert (
            fake.notify_target is None
            and fake.write_target is None
            and fake.writes == []
        ), (
            "invalid GATT characteristic reached I/O: "
            f"notify_target={fake.notify_target!r}, "
            f"write_target={fake.write_target!r}, writes={fake.writes!r}"
        )
        assert fake.notification_callback is None

    assert fake.stop_notify_calls == 0
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_rejects_model_route_gatt_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(UnsupportedDeviceError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="AP S700",
            timeout=0.01,
        )

    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: None,
    )
    with pytest.raises(DeviceNotFoundError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.01,
        )

    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    invalid_gatt = FakeClient()
    invalid_gatt.services = Services(service=False)

    async def establish_invalid(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return invalid_gatt

    monkeypatch.setattr(client_module, "establish_connection", establish_invalid)
    with pytest.raises(ProbeGattValidationError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.01,
        )
    assert invalid_gatt.disconnect_calls == 1

    silent = ProbeClient([])

    async def establish_silent(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return silent

    monkeypatch.setattr(client_module, "establish_connection", establish_silent)
    with pytest.raises(client_module.ProbeStatusTimeoutError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.05,
        )
    assert silent.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_reports_connection_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    async def establish_slow(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        await asyncio.sleep(0.02)
        return FakeClient()

    monkeypatch.setattr(client_module, "establish_connection", establish_slow)
    with pytest.raises(ProbeConnectionTimeoutError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.001,
        )


@pytest.mark.asyncio
async def test_probe_reports_notification_setup_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NotifyFailClient(ProbeClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            del characteristic, callback
            raise FakeBleakError("notify failed")

    failing = NotifyFailClient([])

    async def establish_notify_fail(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return failing

    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    monkeypatch.setattr(client_module, "establish_connection", establish_notify_fail)

    with pytest.raises(ProbeNotificationSetupError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.05,
        )
    assert failing.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_reports_notification_setup_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NotifyTimeoutClient(ProbeClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            del characteristic, callback
            await asyncio.sleep(0.02)

    timing_out = NotifyTimeoutClient([])

    async def establish_notify_timeout(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return timing_out

    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    monkeypatch.setattr(client_module, "establish_connection", establish_notify_timeout)

    with pytest.raises(ProbeNotificationSetupError, match="timed out"):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.001,
        )
    assert timing_out.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_maps_gatt_validation_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = ProbeClient([])

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return fake

    def timed_out(_client: object) -> object:
        raise TimeoutError("GATT discovery timed out")

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client_module, "_required_characteristics", timed_out)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    with pytest.raises(ProbeNotificationSetupError, match="GATT setup timed out"):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="aa:bb:cc:dd:ee:ff",
            advertised_name="ALLPOWERS R600",
            timeout=0.1,
        )
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_status_deadline_includes_model_resolution(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    import time

    fake = ProbeClient([status_frame])
    identify = probe_module.identify_model
    calls = 0

    def slow_status_resolution(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            time.sleep(0.06)
        return identify(*args, **kwargs)

    monkeypatch.setattr(probe_module, "identify_model", slow_status_resolution)
    with pytest.raises(client_module.ProbeStatusTimeoutError):
        await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.05)
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["timeout", "ble_error"])
async def test_probe_reports_status_request_failures(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    class WriteFailureProbeClient(ProbeClient):
        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            del characteristic, data, response
            if mode == "timeout":
                await asyncio.sleep(0.2)
                return
            raise FakeBleakError("write failed")

    failing = WriteFailureProbeClient([])

    async def establish_write_failure(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return failing

    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    monkeypatch.setattr(client_module, "establish_connection", establish_write_failure)

    if mode == "timeout":
        error_match = "status request timed out"
    else:
        error_match = "status request failed"

    with pytest.raises(ProbeNotificationSetupError, match=error_match):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.1,
        )
    assert failing.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_cleanup_stops_notifications_when_available(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    fake = ProbeClientWithStopNotify([status_frame])

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    result = await client_module.async_probe_device(
        FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        timeout=0.1,
    )

    assert result.status.battery_percent == 73
    assert fake.stop_notify_calls == 1
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_failure", ["ble_error", "unexpected", "timeout"])
@pytest.mark.parametrize("probe_succeeds", [True, False])
async def test_probe_stop_notify_failure_still_disconnects(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    stop_failure: str,
    probe_succeeds: bool,
) -> None:
    """Stop-notify failures cannot skip disconnect or mask the probe outcome."""

    class FailingStopClient(ProbeClientWithStopNotify):
        async def stop_notify(self, characteristic: object) -> None:
            await super().stop_notify(characteristic)
            if stop_failure == "ble_error":
                raise FakeBleakError("stop notifications failed")
            if stop_failure == "unexpected":
                raise RuntimeError("unexpected stop failure")
            await asyncio.Event().wait()

    fake = FailingStopClient([status_frame] if probe_succeeds else [])
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)

    if probe_succeeds:
        result = await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)
        assert result.status.battery_percent == 73
    else:
        with pytest.raises(client_module.ProbeStatusTimeoutError):
            await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.01)

    assert fake.stop_notify_calls == 1
    assert fake.disconnect_calls == 1
    assert not fake.is_connected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "disconnect_failure", ["ble_error", "unexpected", "timeout", "still_connected"]
)
@pytest.mark.parametrize("probe_succeeds", [True, False])
async def test_probe_disconnect_failure_does_not_mask_original_outcome(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    disconnect_failure: str,
    probe_succeeds: bool,
) -> None:
    """Disconnect failures are bounded and do not replace probe outcomes."""

    class FailingDisconnectClient(ProbeClientWithStopNotify):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            if disconnect_failure == "ble_error":
                raise FakeBleakError("disconnect failed")
            if disconnect_failure == "unexpected":
                raise RuntimeError("unexpected disconnect failure")
            if disconnect_failure == "still_connected":
                return
            await asyncio.Event().wait()

    fake = FailingDisconnectClient([status_frame] if probe_succeeds else [])
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)

    if probe_succeeds:
        with pytest.raises(client_module.ProbeTransportOwnershipError):
            await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)
    else:
        with pytest.raises(client_module.ProbeStatusTimeoutError):
            await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.01)

    assert fake.stop_notify_calls == 1
    assert fake.disconnect_calls == 1
    assert fake.is_connected


@pytest.mark.asyncio
async def test_probe_cleanup_exception_is_reported_as_unconfirmed(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    fake = ProbeClient([status_frame])

    async def broken_cleanup(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise RuntimeError("unexpected cleanup failure")

    monkeypatch.setattr(probe_module, "cleanup_probe_client", broken_cleanup)
    with pytest.raises(client_module.ProbeTransportOwnershipError):
        await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)
    assert fake.is_connected


@pytest.mark.asyncio
async def test_probe_retention_failure_does_not_hide_cleanup_failure(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    fake = ProbeClient([status_frame], disconnect_error=FakeBleakError("disconnect"))

    def fail_to_retain(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(client_module, "_retain_probe_transport", fail_to_retain)
    with pytest.raises(client_module.ProbeTransportOwnershipError):
        await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)
    assert fake.is_connected


@pytest.mark.asyncio
@pytest.mark.parametrize("late_stage", ["connect", "notify", "write"])
async def test_probe_rejects_cancellation_resistant_late_stage(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    late_stage: str,
) -> None:
    """The absolute deadline rejects backend operations that return late."""

    class LateNotifyClient(ProbeClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            await super().start_notify(characteristic, callback)
            if late_stage == "notify":
                try:
                    await asyncio.sleep(0.1)
                except asyncio.CancelledError:
                    await asyncio.sleep(0.02)

    class LateWriteClient(ProbeClient):
        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            await FakeClient.write_gatt_char(
                self, characteristic, data, response=response
            )
            if late_stage == "write":
                try:
                    await asyncio.sleep(0.1)
                except asyncio.CancelledError:
                    await asyncio.sleep(0.02)
                assert self.notification_callback is not None
                self.notification_callback(
                    FakeCharacteristic(), bytearray(status_frame)
                )

    fake: ProbeClient = (
        LateNotifyClient([status_frame])
        if late_stage == "notify"
        else LateWriteClient([status_frame])
    )
    if late_stage == "connect":
        fake = ProbeClient([status_frame])

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        if late_stage == "connect":
            try:
                await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                await asyncio.sleep(0.02)
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    expected_error = (
        ProbeConnectionTimeoutError
        if late_stage == "connect"
        else ProbeNotificationSetupError
    )
    with pytest.raises(expected_error):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="aa:bb:cc:dd:ee:ff",
            advertised_name="ALLPOWERS R600",
            timeout=0.01,
        )

    assert fake.disconnect_calls == 1
    assert not fake.is_connected


@pytest.mark.asyncio
async def test_probe_retains_transport_when_stop_notify_is_still_running(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    """A pending teardown stage cannot race a disconnect or a later client."""

    class LateStopClient(ProbeClientWithStopNotify):
        async def stop_notify(self, characteristic: object) -> None:
            await super().stop_notify(characteristic)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0.03)

    fake = LateStopClient([status_frame])
    hass = FakeHass()
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)

    with pytest.raises(client_module.ProbeTransportOwnershipError):
        await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1, hass=hass)

    assert fake.stop_notify_calls == 1
    assert fake.disconnect_calls == 0
    assert fake.is_connected
    lease = hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY]["AA:BB:CC:DD:EE:FF"]
    assert lease.client is fake
    assert len(lease.pending_tasks) == 1
    await asyncio.gather(*lease.pending_tasks)
    await asyncio.gather(*lease.pending_tasks, return_exceptions=True)
    assert all(task.done() for task in lease.pending_tasks)


@pytest.mark.asyncio
async def test_probe_retains_transport_when_disconnect_is_still_running(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    class LateDisconnectClient(ProbeClientWithStopNotify):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0.03)

    fake = LateDisconnectClient([status_frame])
    hass = FakeHass()
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)

    with pytest.raises(client_module.ProbeTransportOwnershipError):
        await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1, hass=hass)

    assert fake.stop_notify_calls == 1
    assert fake.disconnect_calls == 1
    assert fake.is_connected
    lease = hass.data[client_module._PROBE_TRANSPORT_LEASES_KEY]["AA:BB:CC:DD:EE:FF"]
    assert lease.client is fake
    assert len(lease.pending_tasks) == 1
    await asyncio.gather(*lease.pending_tasks)
    await asyncio.gather(*lease.pending_tasks, return_exceptions=True)
    assert all(task.done() for task in lease.pending_tasks)


@pytest.mark.asyncio
async def test_probe_cancellation_during_stop_notify_attempts_disconnect(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    """Task cancellation still enters disconnect cleanup and propagates."""

    entered_stop = asyncio.Event()

    class CancellingStopClient(ProbeClientWithStopNotify):
        async def stop_notify(self, characteristic: object) -> None:
            await super().stop_notify(characteristic)
            entered_stop.set()
            await asyncio.Event().wait()

    fake = CancellingStopClient([status_frame])
    probe = asyncio.create_task(_probe_for_cleanup_test(monkeypatch, fake, timeout=0.1))
    try:
        await asyncio.wait_for(entered_stop.wait(), timeout=1.0)
        probe.cancel()
        await asyncio.sleep(0)
        probe.cancel()
        with pytest.raises(asyncio.CancelledError):
            await probe
    finally:
        if not probe.done():
            probe.cancel()
            await asyncio.gather(probe, return_exceptions=True)

    assert fake.stop_notify_calls == 1
    assert fake.disconnect_calls == 1
    assert not fake.is_connected


@pytest.mark.asyncio
async def test_probe_cleanup_omits_stop_when_notifications_never_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failed subscription still disconnects without stopping notifications."""

    class FailedStartClient(ProbeClientWithStopNotify):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            del characteristic, callback
            raise FakeBleakError("notification setup failed")

    fake = FailedStartClient([])
    with pytest.raises(ProbeNotificationSetupError):
        await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)

    assert fake.stop_notify_calls == 0
    assert fake.disconnect_calls == 1
    assert not fake.is_connected


@pytest.mark.asyncio
async def test_probe_cleanup_confirms_teardown_after_backend_disconnect_flag(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    """Await explicit backend teardown even after its flag turns false."""

    class AlreadyDisconnectedClient(ProbeClientWithStopNotify):
        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            await super().write_gatt_char(characteristic, data, response=response)
            self.is_connected = False

    fake = AlreadyDisconnectedClient([status_frame])
    result = await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)

    assert result.status.battery_percent == 73
    assert fake.stop_notify_calls == 0
    assert fake.disconnect_calls == 1
