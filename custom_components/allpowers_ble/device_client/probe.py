"""HA-independent read-only BLE probing with injected device and route providers."""

from __future__ import annotations
import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic
from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
import bleak_retry_connector as brc
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from .observer import ClientObserver, ObserverSlot
from .model_support import identify_model
from ..protocol import NotificationStreamDecoder, SettingsData, StatusData
from .constants import _LOGGER
from .models import (
    ConnectedRoute,
    DeviceNotFoundError,
    ProbeConnectionTimeoutError,
    ProbeGattValidationError,
    ProbeNotificationSetupError,
    ProbeResult,
    ProbeStatusTimeoutError,
    UnsupportedDeviceError,
)
from collections.abc import Awaitable


def _emit_probe_event(
    slot: ObserverSlot | None, method: str, *event: object, **details: object
) -> None:
    if slot is not None:
        slot.emit(method, *event, **details)


def _probe_transaction_id(slot: ObserverSlot | None) -> str | None:
    return slot.transaction_id() if slot is not None else None


@dataclass(slots=True)
class _ProbePacketState:
    decoder: NotificationStreamDecoder = field(
        default_factory=NotificationStreamDecoder
    )
    status_event: asyncio.Event = field(default_factory=asyncio.Event)
    status: StatusData | None = None
    settings: SettingsData | None = None


def _make_notification_handler(
    state: _ProbePacketState,
    *,
    slot: ObserverSlot | None,
    generation: int,
    profile: str,
    transaction_id: Callable[[], str | None],
) -> Callable[[BleakGATTCharacteristic, bytearray], None]:
    def notification_handler(
        characteristic: BleakGATTCharacteristic, data: bytearray
    ) -> None:
        del characteristic
        current_transaction_id = transaction_id()
        _emit_probe_event(
            slot,
            "notification_received",
            generation,
            bytes(data),
            transaction_id=current_transaction_id,
        )
        discarded_before = state.decoder.discarded_frames
        bytes_before = state.decoder.discarded_bytes
        packets = state.decoder.feed(data)
        _emit_probe_event(
            slot,
            "notification_decoded",
            generation,
            packet_types=tuple(type(packet).__name__ for packet in packets),
            profile=profile,
            hardware_revision=None,
            discarded_frames=state.decoder.discarded_frames - discarded_before,
            discarded_bytes=state.decoder.discarded_bytes - bytes_before,
            transaction_id=current_transaction_id,
        )
        for packet in packets:
            if isinstance(packet, StatusData):
                state.status = packet
                _emit_probe_event(
                    slot,
                    "probe_record",
                    "probe_status_received",
                    generation,
                    transaction_id=current_transaction_id,
                )
                state.status_event.set()
            elif isinstance(packet, SettingsData):
                state.settings = packet
                _emit_probe_event(
                    slot, "probe_record", "probe_settings_received", generation
                )

    return notification_handler


def _remaining(deadline: float) -> float:
    return max(0.001, deadline - monotonic())


async def _connect_probe_client(
    *,
    normalized_address: str,
    advertised_name: str,
    timeout: float,
    slot: ObserverSlot | None,
    generation: int,
    device_provider: Callable[[str], BLEDevice | None],
    establish: Callable[..., Awaitable[BleakClient]],
    connection_attempts: int,
) -> tuple[BleakClient, float]:
    _emit_probe_event(slot, "connection", "connect_attempt", generation)
    device = device_provider(normalized_address)
    if device is None:
        _emit_probe_event(
            slot,
            "connection",
            "connect_failed",
            generation,
            stage="device_selection",
            error_type="DeviceNotFoundError",
        )
        raise DeviceNotFoundError(
            f"No connectable Bluetooth adapter or proxy can reach {normalized_address}"
        )

    def fresh_device_for_retry() -> BLEDevice:
        return device_provider(normalized_address) or device

    deadline = monotonic() + timeout
    try:
        async with asyncio.timeout(_remaining(deadline)):
            client = await establish(
                brc.BleakClientWithServiceCache,
                device,
                advertised_name,
                max_attempts=connection_attempts,
                ble_device_callback=fresh_device_for_retry,
                use_services_cache=True,
            )
    except BaseException as ex:
        _emit_probe_event(
            slot,
            "connection",
            "connect_failed",
            generation,
            stage="gatt_connection",
            error_type=type(ex).__name__,
        )
        if isinstance(ex, TimeoutError):
            raise ProbeConnectionTimeoutError(
                f"Probe connection timed out for {normalized_address}"
            ) from ex
        raise
    return client, deadline


async def _start_probe_notifications(
    client: BleakClient,
    *,
    slot: ObserverSlot | None,
    generation: int,
    normalized_address: str,
    deadline: float,
    notification_handler: Callable[[BleakGATTCharacteristic, bytearray], None],
    get_characteristics: Callable[
        [BleakClient], tuple[BleakGATTCharacteristic, BleakGATTCharacteristic]
    ],
) -> tuple[BleakGATTCharacteristic, BleakGATTCharacteristic]:
    try:
        notify_characteristic, write_characteristic = get_characteristics(client)
    except UnsupportedDeviceError as ex:
        _emit_probe_event(
            slot,
            "probe_record",
            "probe_gatt_rejected",
            generation,
            reason_category="missing_characteristics",
        )
        raise ProbeGattValidationError(str(ex)) from ex
    _emit_probe_event(slot, "probe_record", "probe_gatt_validated", generation)
    try:
        async with asyncio.timeout(_remaining(deadline)):
            await client.start_notify(notify_characteristic, notification_handler)
    except BaseException as ex:
        _emit_probe_event(
            slot,
            "probe_record",
            "probe_notify_failed",
            generation,
            reason_category=("timeout" if isinstance(ex, TimeoutError) else "error"),
        )
        if isinstance(ex, TimeoutError):
            raise ProbeNotificationSetupError(
                f"Probe notification setup timed out for {normalized_address}"
            ) from ex
        if isinstance(ex, BLEAK_RETRY_EXCEPTIONS):
            raise ProbeNotificationSetupError(
                f"Probe notification setup failed for {normalized_address}: {ex}"
            ) from ex
        raise
    _emit_probe_event(slot, "probe_record", "probe_notify_started", generation)
    return notify_characteristic, write_characteristic


async def probe_device(
    *,
    address: str,
    advertised_name: str,
    timeout: float,
    observer: ClientObserver | None,
    device_provider: Callable[[str], BLEDevice | None],
    route_provider: Callable[[object], ConnectedRoute],
    establish: Callable[..., Awaitable[BleakClient]],
    connection_attempts: int,
    write_timeout: float,
    get_characteristics: Callable[
        [BleakClient],
        tuple[BleakGATTCharacteristic, BleakGATTCharacteristic],
    ],
    select_write_mode: Callable[[BleakGATTCharacteristic], bool],
    status_request_encoder: Callable[[], bytes],
) -> ProbeResult:
    """Run a read-only GATT probe with optional, non-owning observations."""
    slot = ObserverSlot(observer) if observer is not None else None
    generation = 1
    normalized_address = address.upper()
    support = identify_model(advertised_name)
    _emit_probe_event(
        slot,
        "connection",
        "model_profile_selected",
        generation,
        profile=support.profile,
        classification=support.classification,
    )
    if not support.supported:
        raise UnsupportedDeviceError(support.reason or "Unsupported model")

    client, deadline = await _connect_probe_client(
        normalized_address=normalized_address,
        advertised_name=advertised_name,
        timeout=timeout,
        slot=slot,
        generation=generation,
        device_provider=device_provider,
        establish=establish,
        connection_attempts=connection_attempts,
    )

    if slot is not None:
        slot.emit("route_connected", generation, route_provider(client))
    _emit_probe_event(slot, "connection", "connected", generation)

    packet_state = _ProbePacketState()
    notify_characteristic: BleakGATTCharacteristic | None = None
    notify_started = False
    probe_transaction_id: str | None = None
    notification_handler = _make_notification_handler(
        packet_state,
        slot=slot,
        generation=generation,
        profile=support.profile,
        transaction_id=lambda: probe_transaction_id,
    )

    try:
        notify_characteristic, write_characteristic = await _start_probe_notifications(
            client,
            slot=slot,
            generation=generation,
            normalized_address=normalized_address,
            deadline=deadline,
            notification_handler=notification_handler,
            get_characteristics=get_characteristics,
        )
        notify_started = True

        frame = status_request_encoder()
        with_response = select_write_mode(write_characteristic)
        probe_transaction_id = _probe_transaction_id(slot)
        _emit_probe_event(
            slot,
            "write",
            "write_attempt",
            generation,
            transaction_id=probe_transaction_id,
            frame=frame,
            write_with_response=with_response,
        )
        try:
            async with asyncio.timeout(_remaining(deadline)):
                await client.write_gatt_char(
                    write_characteristic,
                    frame,
                    response=with_response,
                )
        except BaseException as ex:
            _emit_probe_event(
                slot,
                "write",
                "write_error",
                generation,
                transaction_id=probe_transaction_id,
                error_type=type(ex).__name__,
                reason_category=(
                    "timeout" if isinstance(ex, TimeoutError) else "write_failure"
                ),
            )
            if isinstance(ex, TimeoutError):
                raise ProbeNotificationSetupError(
                    f"Probe status request timed out for {normalized_address}"
                ) from ex
            if isinstance(ex, BLEAK_RETRY_EXCEPTIONS):
                raise ProbeNotificationSetupError(
                    f"Probe status request failed for {normalized_address}: {ex}"
                ) from ex
            raise
        _emit_probe_event(
            slot,
            "write",
            "write_ok",
            generation,
            transaction_id=probe_transaction_id,
        )

        try:
            async with asyncio.timeout(_remaining(deadline)):
                await packet_state.status_event.wait()
        except TimeoutError as ex:
            _emit_probe_event(slot, "probe_record", "probe_status_timeout", generation)
            raise ProbeStatusTimeoutError(
                f"Probe status timed out for {normalized_address}"
            ) from ex

        if packet_state.status is None:  # pragma: no cover - event invariant
            raise TimeoutError("Status event was set without a status frame")
        resolved_support = identify_model(
            advertised_name,
            hardware_version=(
                packet_state.settings.hardware_version
                if packet_state.settings
                else None
            ),
            raw_hardware_version=(
                packet_state.settings.raw_hardware_version
                if packet_state.settings
                else None
            ),
        )
        return ProbeResult(
            status=packet_state.status,
            settings=packet_state.settings,
            model_support=resolved_support,
        )
    finally:
        if client.is_connected:
            try:
                if notify_started and notify_characteristic is not None:
                    try:
                        stop_notify = getattr(client, "stop_notify", None)
                        if callable(stop_notify):
                            async with asyncio.timeout(write_timeout):
                                await stop_notify(notify_characteristic)
                            _emit_probe_event(
                                slot, "probe_record", "probe_notify_stopped", generation
                            )
                    except Exception:
                        _emit_probe_event(
                            slot,
                            "probe_record",
                            "probe_notify_stop_failed",
                            generation,
                        )
                        _LOGGER.debug(
                            "Probe notification cleanup failed for %s",
                            normalized_address,
                            exc_info=True,
                        )
            finally:
                try:
                    async with asyncio.timeout(write_timeout):
                        await client.disconnect()
                    _emit_probe_event(
                        slot,
                        "connection",
                        "disconnected",
                        generation,
                        stage="probe_cleanup",
                    )
                except Exception:
                    _emit_probe_event(
                        slot, "probe_record", "probe_disconnect_failed", generation
                    )
                    _LOGGER.debug(
                        "Probe disconnect failed for %s",
                        normalized_address,
                        exc_info=True,
                    )
