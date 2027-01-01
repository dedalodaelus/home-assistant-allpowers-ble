"""HA-independent device client notifications for the device state owner."""

from __future__ import annotations
import asyncio
from dataclasses import replace
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from .decisions.transactions import (
    ConfirmationDecision,
    decide_confirmation,
)
from .setup import check_setup_deadline
from .setup import session_matches
from ..protocol import (
    DeviceNameData,
    SettingsData,
    StatusData,
    StateUnavailableError,
    preserved_output_flags,
)
from .gatt import _write_with_response
from .models import NotConnectedError, WriteNotAttemptedError
from .utils import _utcnow
from . import acquisition
from . import transactions as _transactions
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


def _handle_status_packet(
    owner: AllpowersDeviceClient, packet: StatusData, now: float
) -> None:
    owner._status = packet
    owner._status_monotonic = now
    owner._status_version += 1
    owner._session_status_notification_count += 1
    if acquisition.uses_passive_status(owner):
        owner._persist_model_identity_if_validated()
    poll_id = owner._runtime_status_poll_id
    if (
        poll_id is not None
        and owner._runtime_status_poll_generation == owner._active_session_generation
    ):
        owner._runtime_status_poll_response_id = poll_id
    if (
        owner._output_blocked_until_version is not None
        and owner._status_version >= owner._output_blocked_until_version
    ):
        owner._output_blocked_until_version = (
            None
            if _transactions.output_contract_accepts(owner, packet)
            else owner._status_version + 1
        )
    pending_output = owner._pending_output_transaction
    if pending_output is not None:
        output_decision = decide_confirmation(
            pending_output,
            active_generation=owner._active_session_generation,
            now=now,
            packet_version=owner._status_version,
            packet_valid=(
                owner._active_session_generation == pending_output.session_generation
                and now <= pending_output.confirm_deadline_monotonic
                and owner._status_version > pending_output.source_version
                and _transactions.issuing_contract_accepts(
                    owner, pending_output, packet
                )
            ),
            target_matches=(
                packet.dc_enabled == pending_output.target_dc
                and packet.ac_enabled == pending_output.target_ac
                and packet.light_enabled == pending_output.target_light
                and preserved_output_flags(
                    owner._runtime_model_support().profile, packet
                )
                == pending_output.target_preserved_flags
            ),
        )
        if output_decision.event is not None:
            owner._observe_transaction(
                output_decision.event,
                pending_output,
                reason=output_decision.reason,
            )
        _notify_transaction_listener(pending_output, output_decision)
        if output_decision.timed_out:
            owner._output_blocked_until_version = (
                None
                if _transactions.output_contract_accepts(owner, packet)
                else owner._status_version + 1
            )
        owner._pending_output_transaction = output_decision.transaction
    owner._ready_event.set()
    owner._readiness_changed_event.set()
    owner._hil_status_event.set()
    owner._mark_functionally_healthy(
        owner._active_session_generation,
        owner._runtime_status_poll_id,
    )


def _handle_settings_packet(
    owner: AllpowersDeviceClient, packet: SettingsData, now: float
) -> None:
    previous_settings = owner._settings
    if previous_settings is not None and (
        previous_settings.hardware_version != packet.hardware_version
        or previous_settings.raw_hardware_version != packet.raw_hardware_version
        or previous_settings.firmware_version != packet.firmware_version
        or previous_settings.raw_firmware_version != packet.raw_firmware_version
    ):
        owner._revoke_hil_grants()
    owner._settings = packet
    owner._settings_monotonic = now
    owner._session_hardware_revision = (
        packet.hardware_version,
        packet.raw_hardware_version,
    )
    owner._persist_model_identity_if_validated()
    owner._settings_version += 1
    if (
        owner._settings_blocked_until_version is not None
        and owner._settings_version >= owner._settings_blocked_until_version
    ):
        owner._settings_blocked_until_version = None
    pending_settings = owner._pending_settings_transaction
    if pending_settings is not None:
        settings_decision = decide_confirmation(
            pending_settings,
            active_generation=owner._active_session_generation,
            now=now,
            packet_version=owner._settings_version,
            packet_valid=(
                owner._active_session_generation == pending_settings.session_generation
                and now <= pending_settings.confirm_deadline_monotonic
                and owner._settings_version > pending_settings.source_version
                and not owner._settings_validator(
                    owner._runtime_model_support().profile, packet
                )
            ),
            target_matches=packet == pending_settings.target,
        )
        if settings_decision.event is not None:
            owner._observe_transaction(
                settings_decision.event,
                pending_settings,
                reason=settings_decision.reason,
            )
        _notify_transaction_listener(pending_settings, settings_decision)
        if settings_decision.timed_out:
            owner._settings_blocked_until_version = None
        owner._pending_settings_transaction = settings_decision.transaction


def _notify_transaction_listener(
    transaction: object, decision: ConfirmationDecision[Any]
) -> None:
    """Deliver a packet decision without making the listener a state owner."""
    listener = getattr(transaction, "listener", None)
    if listener is None:
        return
    if decision.contradicted:
        listener.telemetry_contradicted()
    if decision.end is not None:
        listener.finished(decision.end)


def _notification_handler(
    owner: AllpowersDeviceClient,
    characteristic: BleakGATTCharacteristic,
    data: bytearray,
) -> None:
    if owner._observer is not None:
        owner._observer.emit(
            "notification_received", owner._active_session_generation, bytes(data)
        )
    del characteristic
    owner._statistics = replace(
        owner._statistics,
        notifications=owner._statistics.notifications + 1,
    )
    discarded_bytes_before = owner._decoder.discarded_bytes
    discarded_before = owner._decoder.discarded_frames
    packets = owner._decoder.feed(data)
    discarded_bytes = owner._decoder.discarded_bytes - discarded_bytes_before
    discarded = owner._decoder.discarded_frames - discarded_before
    if discarded_bytes or discarded:
        owner._statistics = replace(
            owner._statistics,
            parser_discards=owner._statistics.parser_discards + discarded_bytes,
            protocol_errors=owner._statistics.protocol_errors + discarded,
        )

    for packet in packets:
        now = owner._loop_time()
        owner._last_packet_monotonic = now
        owner._last_packet_at = _utcnow()
        owner._statistics = replace(
            owner._statistics,
            valid_packets=owner._statistics.valid_packets + 1,
        )
        if isinstance(packet, StatusData):
            _handle_status_packet(owner, packet, now)
        elif isinstance(packet, SettingsData):
            _handle_settings_packet(owner, packet, now)
        elif isinstance(packet, DeviceNameData) and packet.name:
            owner._advertised_name = packet.name
            owner._observe_model_identity(packet.name.strip())

    if owner._observer is not None:
        latest_status = next(
            (packet for packet in reversed(packets) if isinstance(packet, StatusData)),
            None,
        )
        owner._observer.emit(
            "notification_decoded",
            owner._active_session_generation,
            packet_types=tuple(type(packet).__name__ for packet in packets),
            status_measurement=(
                {
                    "battery": latest_status.battery_percent,
                    "input_power": latest_status.input_power_w,
                    "output_power": latest_status.output_power_w,
                    "remaining_time": latest_status.remaining_minutes,
                }
                if latest_status is not None
                else None
            ),
            profile=owner._runtime_model_support().profile,
            hardware_revision=(
                owner._session_hardware_revision[0]
                if owner._session_hardware_revision is not None
                else None
            ),
            discarded_frames=discarded,
            discarded_bytes=discarded_bytes,
        )
    if packets or discarded or discarded_bytes:
        owner._reported_freshness = owner._freshness(owner._loop_time())
        owner._wake_maintenance_loop()
        owner._emit_update()


async def _write_frame_unlocked(
    owner: AllpowersDeviceClient, frame: bytes, *, observation_id: str | None = None
) -> None:
    client = owner._client
    characteristic = owner._write_characteristic
    active_generation = owner._active_session_generation
    if (
        not owner._connected
        or client is None
        or not client.is_connected
        or characteristic is None
        or active_generation is None
    ):
        if owner._observer is not None:
            owner._observer.emit(
                "write",
                "write_rejected",
                active_generation,
                transaction_id=observation_id,
                frame=frame,
            )
        raise WriteNotAttemptedError("The ALLPOWERS device is not connected")

    if owner._observer is not None:
        owner._observer.emit(
            "write",
            "write_attempt",
            active_generation,
            transaction_id=observation_id,
            frame=frame,
            write_with_response=_write_with_response(characteristic),
        )
    try:
        async with asyncio.timeout(owner._write_timeout()):
            await client.write_gatt_char(
                characteristic,
                frame,
                response=_write_with_response(characteristic),
            )
        if not session_matches(owner, active_generation, client):
            raise NotConnectedError("The ALLPOWERS device session changed")
        if owner._observer is not None:
            owner._observer.emit(
                "write",
                "write_ok",
                active_generation,
                transaction_id=observation_id,
            )
    except (TimeoutError, *BLEAK_RETRY_EXCEPTIONS) as ex:
        if owner._observer is not None:
            owner._observer.emit(
                "write",
                "write_error",
                active_generation,
                transaction_id=observation_id,
                error_type=type(ex).__name__,
                reason_category="transport_failure",
            )
        owner._statistics = replace(
            owner._statistics,
            write_errors=owner._statistics.write_errors + 1,
        )
        check_setup_deadline(getattr(owner, "_runtime_setup_deadline", None))
        if session_matches(owner, active_generation, client):
            owner._last_error = f"{type(ex).__name__}: {ex}"
            if owner._disconnect_reason_category is None:
                owner._disconnect_reason_category = "write_failure"
            owner._request_disconnect(owner._retry_route_generation)
            owner._emit_update()
        raise
    except (Exception, asyncio.CancelledError) as ex:
        if owner._observer is not None:
            owner._observer.emit(
                "write_unexpected_error",
                active_generation,
                transaction_id=observation_id,
                error_type=type(ex).__name__,
                session_changed=isinstance(ex, NotConnectedError),
                cancelled=isinstance(ex, asyncio.CancelledError),
            )
        raise


def _schedule_status_refresh(owner: AllpowersDeviceClient) -> None:
    if acquisition.uses_passive_status(owner):
        return
    if owner._refresh_task is not None:
        owner._refresh_task.cancel()
    owner._refresh_task = asyncio.create_task(
        owner._delayed_status_refresh(),
        name=f"allpowers-command-refresh-{owner.address}",
    )


async def _delayed_status_refresh(owner: AllpowersDeviceClient) -> None:
    try:
        await asyncio.sleep(owner._command_refresh_delay())
        await owner.async_request_status()
    except asyncio.CancelledError:
        raise
    except (
        NotConnectedError,
        TimeoutError,
        StateUnavailableError,
        *BLEAK_RETRY_EXCEPTIONS,
    ):
        return
    finally:
        if owner._refresh_task is asyncio.current_task():
            owner._refresh_task = None
