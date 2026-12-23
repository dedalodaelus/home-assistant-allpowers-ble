"""HA-independent read-only BLE probing with injected device and route providers."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any

import bleak_retry_connector as brc
from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS

from ..protocol import NotificationStreamDecoder, SettingsData, StatusData
from .constants import _LOGGER
from .model_support import identify_model
from .models import (
    ConnectedRoute,
    DeviceNotFoundError,
    ProbeConnectionTimeoutError,
    ProbeGattValidationError,
    ProbeNotificationSetupError,
    ProbeResult,
    ProbeStatusTimeoutError,
    ProbeTransportOwnershipError,
    UnsupportedDeviceError,
)
from .observer import ClientObserver, ObserverSlot
from .probe_cleanup import ProbeCleanupOutcome, cleanup_probe_client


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


@dataclass(slots=True)
class _ProbeProgress:
    notify_characteristic: BleakGATTCharacteristic | None = None
    notify_started: bool = False


def _make_notification_handler(
    state: _ProbePacketState,
    *,
    slot: ObserverSlot | None,
    generation: int,
    profile: str,
    deadline: float,
    transaction_id: Callable[[], str | None],
) -> Callable[[BleakGATTCharacteristic, bytearray], None]:
    def notification_handler(
        characteristic: BleakGATTCharacteristic, data: bytearray
    ) -> None:
        del characteristic
        if monotonic() >= deadline:
            return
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
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Probe deadline expired")
    return remaining


def _cancellation_count() -> int:
    task = asyncio.current_task()
    return task.cancelling() if task is not None else 0


def _raise_if_cancelled_since(previous_count: int) -> None:
    if _cancellation_count() > previous_count:
        raise asyncio.CancelledError


async def _await_cleanup_outcome(
    cleanup_task: asyncio.Task[ProbeCleanupOutcome],
    *,
    primary_error: BaseException | None,
    tracked_tasks: list[asyncio.Task[Any]],
) -> tuple[ProbeCleanupOutcome, BaseException | None]:
    """Join shielded cleanup without spinning if its inner task is cancelled."""

    def pending_tasks() -> tuple[asyncio.Task[Any], ...]:
        return tuple(task for task in tracked_tasks if not task.done())

    outcome: ProbeCleanupOutcome | None = None
    while outcome is None:
        try:
            outcome = await asyncio.shield(cleanup_task)
        except asyncio.CancelledError as ex:
            if primary_error is None:
                primary_error = ex
            if cleanup_task.done():
                if cleanup_task.cancelled():
                    outcome = ProbeCleanupOutcome(
                        error=ProbeTransportOwnershipError(
                            "Probe cleanup was cancelled before transport release "
                            "could be confirmed."
                        ),
                        pending_tasks=pending_tasks(),
                    )
                else:
                    try:
                        outcome = cleanup_task.result()
                    except BaseException as cleanup_error:
                        outcome = ProbeCleanupOutcome(
                            error=cleanup_error,
                            pending_tasks=pending_tasks(),
                        )
        except BaseException:
            outcome = ProbeCleanupOutcome(
                error=ProbeTransportOwnershipError(
                    "Probe cleanup failed before transport release could be confirmed."
                ),
                pending_tasks=pending_tasks(),
            )
    return outcome, primary_error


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
    progress: _ProbeProgress,
    notification_handler: Callable[[BleakGATTCharacteristic, bytearray], None],
    get_characteristics: Callable[
        [BleakClient], tuple[BleakGATTCharacteristic, BleakGATTCharacteristic]
    ],
) -> tuple[BleakGATTCharacteristic, BleakGATTCharacteristic]:
    try:
        _remaining(deadline)
        notify_characteristic, write_characteristic = get_characteristics(client)
        progress.notify_characteristic = notify_characteristic
        _remaining(deadline)
    except UnsupportedDeviceError as ex:
        _emit_probe_event(
            slot,
            "probe_record",
            "probe_gatt_rejected",
            generation,
            reason_category="missing_characteristics",
        )
        raise ProbeGattValidationError(str(ex)) from ex
    except TimeoutError as ex:
        _emit_probe_event(
            slot,
            "probe_record",
            "probe_notify_failed",
            generation,
            reason_category="timeout",
        )
        raise ProbeNotificationSetupError(
            f"Probe GATT setup timed out for {normalized_address}"
        ) from ex
    _emit_probe_event(slot, "probe_record", "probe_gatt_validated", generation)
    task_cancellations = _cancellation_count()
    try:
        async with asyncio.timeout(_remaining(deadline)) as stage_timeout:
            await client.start_notify(notify_characteristic, notification_handler)
        progress.notify_started = True
        if stage_timeout.expired():
            raise TimeoutError("Probe notification setup exceeded its deadline")
        _raise_if_cancelled_since(task_cancellations)
        _remaining(deadline)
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


async def _read_probe_result(
    client: BleakClient,
    *,
    slot: ObserverSlot | None,
    generation: int,
    normalized_address: str,
    advertised_name: str,
    deadline: float,
    support_profile: str,
    passive_telemetry: bool,
    progress: _ProbeProgress,
    get_characteristics: Callable[
        [BleakClient], tuple[BleakGATTCharacteristic, BleakGATTCharacteristic]
    ],
    select_write_mode: Callable[[BleakGATTCharacteristic], bool],
    status_request_encoder: Callable[[], bytes],
) -> ProbeResult:
    packet_state = _ProbePacketState()
    probe_transaction_id: str | None = None
    notification_handler = _make_notification_handler(
        packet_state,
        slot=slot,
        generation=generation,
        profile=support_profile,
        deadline=deadline,
        transaction_id=lambda: probe_transaction_id,
    )
    _, write_characteristic = await _start_probe_notifications(
        client,
        slot=slot,
        generation=generation,
        normalized_address=normalized_address,
        deadline=deadline,
        progress=progress,
        notification_handler=notification_handler,
        get_characteristics=get_characteristics,
    )

    if not passive_telemetry:
        await _send_probe_status_request(
            client,
            write_characteristic,
            slot=slot,
            generation=generation,
            normalized_address=normalized_address,
            deadline=deadline,
            select_write_mode=select_write_mode,
            status_request_encoder=status_request_encoder,
        )

    try:
        async with asyncio.timeout(_remaining(deadline)):
            await packet_state.status_event.wait()
        _remaining(deadline)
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
            packet_state.settings.hardware_version if packet_state.settings else None
        ),
        raw_hardware_version=(
            packet_state.settings.raw_hardware_version
            if packet_state.settings
            else None
        ),
    )
    try:
        _remaining(deadline)
    except TimeoutError as ex:
        raise ProbeStatusTimeoutError(
            f"Probe status timed out for {normalized_address}"
        ) from ex
    return ProbeResult(
        status=packet_state.status,
        settings=packet_state.settings,
        model_support=resolved_support,
    )


async def _send_probe_status_request(
    client: BleakClient,
    write_characteristic: BleakGATTCharacteristic,
    *,
    slot: ObserverSlot | None,
    generation: int,
    normalized_address: str,
    deadline: float,
    select_write_mode: Callable[[BleakGATTCharacteristic], bool],
    status_request_encoder: Callable[[], bytes],
) -> None:
    """Request initial status for profiles that use active polling."""
    probe_transaction_id: str | None = None
    try:
        frame = status_request_encoder()
        with_response = select_write_mode(write_characteristic)
        _remaining(deadline)
        task_cancellations = _cancellation_count()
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
        async with asyncio.timeout(_remaining(deadline)) as stage_timeout:
            await client.write_gatt_char(
                write_characteristic,
                frame,
                response=with_response,
            )
        if stage_timeout.expired():
            raise TimeoutError("Probe status request exceeded its deadline")
        _raise_if_cancelled_since(task_cancellations)
        _remaining(deadline)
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
    retain_unresolved_transport: Callable[
        [BleakClient, tuple[asyncio.Task[Any], ...]], None
    ],
    register_cleanup_task: Callable[[BleakClient, asyncio.Task[Any]], None],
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

    progress = _ProbeProgress()
    result: ProbeResult | None = None
    primary_error: BaseException | None = None
    client: BleakClient | None = None
    deadline: float | None = None
    connection_cancellations = _cancellation_count()
    try:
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
        assert deadline is not None
        try:
            _remaining(deadline)
        except TimeoutError as ex:
            raise ProbeConnectionTimeoutError(
                "Probe connection completed after its absolute deadline"
            ) from ex
        _raise_if_cancelled_since(connection_cancellations)
        if slot is not None:
            slot.emit("route_connected", generation, route_provider(client))
        _emit_probe_event(slot, "connection", "connected", generation)
        result = await _read_probe_result(
            client,
            slot=slot,
            generation=generation,
            normalized_address=normalized_address,
            advertised_name=advertised_name,
            deadline=deadline,
            support_profile=support.profile,
            passive_telemetry=support.passive_telemetry,
            progress=progress,
            get_characteristics=get_characteristics,
            select_write_mode=select_write_mode,
            status_request_encoder=status_request_encoder,
        )
    except BaseException as ex:
        primary_error = ex

    if client is None:
        assert primary_error is not None
        raise primary_error
    owned_client = client

    tracked_cleanup_tasks: list[asyncio.Task[Any]] = []

    def track_pending_cleanup_task(task: asyncio.Task[Any]) -> None:
        tracked_cleanup_tasks.append(task)
        register_cleanup_task(owned_client, task)

    cleanup_task = asyncio.create_task(
        cleanup_probe_client(
            owned_client,
            slot=slot,
            generation=generation,
            notify_characteristic=progress.notify_characteristic,
            notify_started=progress.notify_started,
            timeout=write_timeout,
            track_task=track_pending_cleanup_task,
        )
    )
    cleanup_outcome, primary_error = await _await_cleanup_outcome(
        cleanup_task,
        primary_error=primary_error,
        tracked_tasks=tracked_cleanup_tasks,
    )

    if cleanup_outcome.error is not None:
        pending_tasks = tuple(
            dict.fromkeys(
                task
                for task in (*cleanup_outcome.pending_tasks, *tracked_cleanup_tasks)
                if not task.done()
            )
        )
        try:
            retain_unresolved_transport(
                owned_client,
                pending_tasks,
            )
        except Exception as ex:
            _LOGGER.error(
                "Failed to retain ownership of an unresolved probe transport (%s)",
                type(ex).__name__,
            )
        if primary_error is not None:
            primary_error.add_note(
                "Probe transport cleanup was not confirmed "
                f"({type(cleanup_outcome.error).__name__})."
            )
            raise primary_error
        raise cleanup_outcome.error
    if primary_error is not None:
        raise primary_error
    if result is None:  # pragma: no cover - success invariant
        raise RuntimeError("Probe completed without a result")
    return result
