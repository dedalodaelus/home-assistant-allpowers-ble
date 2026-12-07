"""HA-independent read-only BLE probing with injected device and route providers."""

from __future__ import annotations
import asyncio
from collections.abc import Callable
from time import monotonic
from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
import bleak_retry_connector as brc
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from .client_observer import ClientObserver, ObserverSlot
from .model_support import identify_model
from .protocol import NotificationStreamDecoder, SettingsData, StatusData
from .device_client_constants import _LOGGER
from .device_client_models import (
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
    if slot is not None:
        slot.emit(
            "connection",
            "model_profile_selected",
            generation,
            profile=support.profile,
            classification=support.classification,
        )
    if not support.supported:
        raise UnsupportedDeviceError(support.reason or "Unsupported model")

    def fresh_device() -> BLEDevice | None:
        return device_provider(normalized_address)

    if slot is not None:
        slot.emit("connection", "connect_attempt", generation)
    device = fresh_device()
    if device is None:
        if slot is not None:
            slot.emit(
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
        return fresh_device() or device

    deadline = monotonic() + timeout

    def remaining(stage: str) -> float:
        del stage
        return max(0.001, deadline - monotonic())

    try:
        async with asyncio.timeout(remaining("connection")):
            client = await establish(
                brc.BleakClientWithServiceCache,
                device,
                advertised_name,
                max_attempts=connection_attempts,
                ble_device_callback=fresh_device_for_retry,
                use_services_cache=True,
            )
    except BaseException as ex:
        if slot is not None:
            slot.emit(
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

    if slot is not None:
        slot.emit("route_connected", generation, route_provider(client))
        slot.emit("connection", "connected", generation)

    decoder = NotificationStreamDecoder()
    status: StatusData | None = None
    settings: SettingsData | None = None
    status_event = asyncio.Event()
    notify_characteristic: BleakGATTCharacteristic | None = None
    notify_started = False
    probe_transaction_id: str | None = None

    def notification_handler(
        characteristic: BleakGATTCharacteristic,
        data: bytearray,
    ) -> None:
        nonlocal status, settings
        del characteristic
        if slot is not None:
            slot.emit(
                "notification_received",
                generation,
                bytes(data),
                transaction_id=probe_transaction_id,
            )
        discarded_before = decoder.discarded_frames
        bytes_before = decoder.discarded_bytes
        packets = decoder.feed(data)
        if slot is not None:
            slot.emit(
                "notification_decoded",
                generation,
                packet_types=tuple(type(packet).__name__ for packet in packets),
                profile=support.profile,
                hardware_revision=None,
                discarded_frames=decoder.discarded_frames - discarded_before,
                discarded_bytes=decoder.discarded_bytes - bytes_before,
                transaction_id=probe_transaction_id,
            )
        for packet in packets:
            if isinstance(packet, StatusData):
                status = packet
                if slot is not None:
                    slot.emit(
                        "probe_record",
                        "probe_status_received",
                        generation,
                        transaction_id=probe_transaction_id,
                    )
                status_event.set()
            elif isinstance(packet, SettingsData):
                settings = packet
                if slot is not None:
                    slot.emit("probe_record", "probe_settings_received", generation)

    try:
        try:
            notify_characteristic, write_characteristic = get_characteristics(client)
        except UnsupportedDeviceError as ex:
            if slot is not None:
                slot.emit(
                    "probe_record",
                    "probe_gatt_rejected",
                    generation,
                    reason_category="missing_characteristics",
                )
            raise ProbeGattValidationError(str(ex)) from ex
        if slot is not None:
            slot.emit("probe_record", "probe_gatt_validated", generation)

        try:
            async with asyncio.timeout(remaining("notify")):
                await client.start_notify(notify_characteristic, notification_handler)
            notify_started = True
        except BaseException as ex:
            if slot is not None:
                slot.emit(
                    "probe_record",
                    "probe_notify_failed",
                    generation,
                    reason_category=(
                        "timeout" if isinstance(ex, TimeoutError) else "error"
                    ),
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
        if slot is not None:
            slot.emit("probe_record", "probe_notify_started", generation)

        frame = status_request_encoder()
        with_response = select_write_mode(write_characteristic)
        if slot is not None:
            probe_transaction_id = slot.transaction_id()
        if slot is not None:
            slot.emit(
                "write",
                "write_attempt",
                generation,
                transaction_id=probe_transaction_id,
                frame=frame,
                write_with_response=with_response,
            )
        try:
            async with asyncio.timeout(remaining("status_request")):
                await client.write_gatt_char(
                    write_characteristic,
                    frame,
                    response=with_response,
                )
        except BaseException as ex:
            if slot is not None:
                slot.emit(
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
        if slot is not None:
            slot.emit(
                "write",
                "write_ok",
                generation,
                transaction_id=probe_transaction_id,
            )

        try:
            async with asyncio.timeout(remaining("status")):
                await status_event.wait()
        except TimeoutError as ex:
            if slot is not None:
                slot.emit("probe_record", "probe_status_timeout", generation)
            raise ProbeStatusTimeoutError(
                f"Probe status timed out for {normalized_address}"
            ) from ex

        if status is None:  # pragma: no cover - event invariant
            raise TimeoutError("Status event was set without a status frame")
        resolved_support = identify_model(
            advertised_name,
            hardware_version=settings.hardware_version if settings else None,
            raw_hardware_version=(settings.raw_hardware_version if settings else None),
        )
        return ProbeResult(
            status=status,
            settings=settings,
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
                            if slot is not None:
                                slot.emit(
                                    "probe_record", "probe_notify_stopped", generation
                                )
                    except Exception:
                        if slot is not None:
                            slot.emit(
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
                    if slot is not None:
                        slot.emit(
                            "connection",
                            "disconnected",
                            generation,
                            stage="probe_cleanup",
                        )
                except Exception:
                    if slot is not None:
                        slot.emit(
                            "probe_record",
                            "probe_disconnect_failed",
                            generation,
                        )
                    _LOGGER.debug(
                        "Probe disconnect failed for %s",
                        normalized_address,
                        exc_info=True,
                    )
