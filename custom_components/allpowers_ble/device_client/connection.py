"""HA-independent device client connection for the device state owner."""

from __future__ import annotations
import asyncio
from collections.abc import Callable
from dataclasses import replace
from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from .constants import WRITE_TIMEOUT
from .setup import RuntimeSetupDeadline
from .setup import make_notify_handler, session_matches
from .model_support import identify_model
from ..protocol import NotificationStreamDecoder, encode_status_request
from .constants import _LOGGER
from .gatt import _required_characteristics
from .models import (
    ConnectionFailureOutcome,
    DeviceNotFoundError,
    UnsupportedDeviceError,
)
from .reconnect import observe_retry_route
from .utils import _utcnow
from . import acquisition
from . import transport_release
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


def _clear_cached_session_state(owner: AllpowersDeviceClient) -> None:
    """Make cached telemetry and pending writes non-authoritative for new GATT."""
    owner._status_monotonic = None
    owner._settings_monotonic = None
    owner._last_packet_monotonic = None
    owner._last_status_request_monotonic = None
    owner._status_poll_retry_not_before_monotonic = None
    owner._last_settings_keepalive_monotonic = None
    owner._last_settings_keepalive_attempt_monotonic = None
    owner._settings_keepalive_retry_not_before_monotonic = None
    owner._status_version = 0
    owner._settings_version = 0
    owner._pending_output_transaction = None
    owner._pending_settings_transaction = None
    owner._output_blocked_until_version = None
    owner._settings_blocked_until_version = None
    owner._initial_settings_keepalive_pending = owner._options.settings_keepalive
    owner._reported_freshness = (False, False)


def _record_connected_session(
    owner: AllpowersDeviceClient, session_generation: int
) -> None:
    owner._connected = True
    owner._readiness_changed_event.set()
    owner._connected_monotonic = owner._loop_time()
    owner._last_connected_at = _utcnow()
    if owner._observer is not None:
        owner._observer.emit("connection", "connected", session_generation)
    owner._last_error = None
    owner._persist_model_identity_if_validated()
    owner._statistics = replace(
        owner._statistics,
        successful_connections=owner._statistics.successful_connections + 1,
    )


async def _discard_invalidated_connection(
    owner: AllpowersDeviceClient,
    client: BleakClient,
    session_generation: int,
) -> bool:
    """Clean up a connector result whose session lost authority while pending."""
    if owner._active_session_generation == session_generation:
        return False
    cleanup_task = asyncio.create_task(
        owner._cleanup_failed_connection(
            client,
            published=False,
            session_generation=session_generation,
        ),
        name=f"allpowers-stale-connect-cleanup-{owner.address}",
    )
    cancelled: asyncio.CancelledError | None = None
    while not cleanup_task.done():
        try:
            await asyncio.shield(cleanup_task)
        except asyncio.CancelledError as ex:
            cancelled = cancelled or ex
        except Exception:
            break
    try:
        cleanup_task.result()
    except BaseException:
        if owner._client is None:
            owner._client = client
        if cancelled is None:
            raise
    if cancelled is not None:
        raise cancelled
    return True


async def _acquire_runtime_connection(
    owner: AllpowersDeviceClient, session_generation: int
) -> BleakClient | None:
    """Select a route, acquire the transport, and record acquisition failures."""
    stage = "device_selection"
    no_route = False
    try:
        device = owner._fresh_ble_device()
        observe_retry_route(owner, device, allow_early_retry=False)
        if device is None:
            no_route = True
            raise DeviceNotFoundError(
                "No connectable Bluetooth adapter or proxy can currently reach "
                f"{owner.address}"
            )

        def fresh_device_for_retry() -> BLEDevice:
            return owner._fresh_ble_device() or device

        stage = "model_support"
        support = identify_model(owner._device_identity)
        if owner._observer is not None:
            owner._observer.emit(
                "connection",
                "model_profile_selected",
                session_generation,
                profile=support.profile,
                classification=support.classification,
            )
        if not support.supported and not owner._identity_conflicted:
            raise UnsupportedDeviceError(support.reason or "Unsupported model")

        stage = "gatt_connection"
        client = await owner._establish_connection(
            owner._bleak_client_factory(),
            device,
            owner._advertised_name,
            disconnected_callback=owner._make_disconnected_callback(session_generation),
            max_attempts=owner._connection_attempts,
            ble_device_callback=fresh_device_for_retry,
            use_services_cache=True,
        )
        if await _discard_invalidated_connection(owner, client, session_generation):
            return None
        # Capture the effective backend before HA can untrack on disconnect.
        route = owner._route_provider(client)
        owner._connected_route = (session_generation, route)
        if owner._observer is not None:
            owner._observer.emit("route_connected", session_generation, route)
    except BaseException as ex:
        owner._record_connection_failure(stage, session_generation, ex)
        if (
            isinstance(ex, Exception)
            and owner._active_session_generation == session_generation
        ):
            owner._connection_failure = ConnectionFailureOutcome(
                session_generation, "no_route" if no_route else "other"
            )
        owner._active_session_generation = None
        owner._ready_event.clear()
        raise
    return client


async def _connect_once(owner: AllpowersDeviceClient) -> None:
    session_generation = owner._activate_session_generation()
    if owner._observer is not None:
        owner._observer.emit("connection", "connect_attempt", session_generation)
    owner._statistics = replace(
        owner._statistics,
        connection_attempts=owner._statistics.connection_attempts + 1,
    )
    owner._emit_update()

    client = await _acquire_runtime_connection(owner, session_generation)
    if client is None:
        return

    client_published = False
    setup_deadline: RuntimeSetupDeadline | None = None
    try:
        stage = "gatt_validation"
        notify_characteristic, write_characteristic = _required_characteristics(client)
        stage = "operation_lock"
        setup_deadline = owner._runtime_setup_deadline_factory(
            owner._invalidate_runtime_session,
            lambda: owner._record_connection_failure(
                stage, session_generation, TimeoutError()
            ),
            owner._emit_update,
        )
        async with setup_deadline, owner._operation_lock:
            setup_deadline.check()
            owner._client = client
            client_published = True
            owner._write_characteristic = write_characteristic
            _clear_cached_session_state(owner)

            stage = "notification_subscription"
            notification_handler = owner._make_notification_handler(
                session_generation, client, setup_deadline
            )
            await setup_deadline.wait(
                client.start_notify(notify_characteristic, notification_handler)
            )

            _record_connected_session(owner, session_generation)

            stage = "initial_status_request"
            owner._runtime_setup_deadline = setup_deadline
            if not acquisition.uses_passive_status(owner):
                await setup_deadline.wait(
                    owner._write_frame_unlocked(encode_status_request())
                )
                owner._last_status_request_monotonic = owner._loop_time()
            owner._wake_maintenance_loop()
        # The deadline can revoke the session while leaving the setup context.
        if setup_deadline.expired:
            raise TimeoutError("GATT setup deadline expired")
    except BaseException as ex:
        expired = setup_deadline is not None and setup_deadline.expired
        current_attempt = owner._active_session_generation == session_generation
        if not expired:
            owner._record_connection_failure(stage, session_generation, ex)
        # Invalidate before yielding so queued writers cannot use this session.
        owner._active_session_generation = None
        owner._ready_event.clear()

        # Independent cleanup prevents cancellation from abandoning the client.
        cleanup_task = asyncio.create_task(
            owner._cleanup_failed_connection(
                client,
                published=client_published,
                session_generation=session_generation,
            ),
            name=f"allpowers-connect-cleanup-{owner.address}",
        )
        while not cleanup_task.done():
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError:
                # Preserve the *original* exception after cleanup completes.
                continue
            except Exception:
                break
        try:
            cleanup_task.result()
        except (Exception, asyncio.CancelledError) as cleanup_error:
            _LOGGER.error(
                "Failed to disconnect after GATT setup failure (%s)",
                type(cleanup_error).__name__,
            )
            if owner._client is None:
                owner._client = client
            owner._active_session_generation = None
            owner._ready_event.clear()
            owner._connected = False
            owner._write_characteristic = None
            owner._last_error = (
                "GATT cleanup failed after connection setup failure "
                f"({type(cleanup_error).__name__})"
            )
            if transport_release.uncertain_release_is_retryable(owner):
                owner._last_error = "BLE transport release is pending"
                owner._emit_update()
            else:
                owner._set_terminal_runtime_failure(
                    "GATT cleanup failed after connection setup failure "
                    f"({type(cleanup_error).__name__})"
                )
        if (
            isinstance(ex, Exception)
            and (current_attempt or expired)
            and owner._session_generation_counter == session_generation
        ):
            owner._connection_failure = ConnectionFailureOutcome(
                session_generation, "other"
            )
        raise
    owner._connection_failure = None
    owner._emit_update()


async def _cleanup_failed_connection(
    owner: AllpowersDeviceClient,
    client: BleakClient,
    *,
    published: bool,
    session_generation: int | None = None,
) -> None:
    """Release a failed setup using its ownership at publication time."""
    async with asyncio.timeout(WRITE_TIMEOUT):
        if published:
            # Wait for teardown even if it cleared self._client but is disconnecting.
            await owner._disconnect_client(
                failed_client=client, failed_generation=session_generation
            )
        else:
            # Await backend teardown even when it already reports disconnected.
            cancelled, disconnect_error = await _disconnect_transport(
                owner, client, WRITE_TIMEOUT
            )
            if disconnect_error is not None:
                raise disconnect_error
            owner._transport_release_states.pop(id(client), None)
            if cancelled:
                raise asyncio.CancelledError


async def _disconnect_transport(
    owner: AllpowersDeviceClient, client: BleakClient, timeout: float
) -> tuple[bool, BaseException | None]:
    state = transport_release.state_for(owner, client)
    if state.connected_before_first_attempt is None:
        state.connected_before_first_attempt = client.is_connected
    cancelled = False
    disconnect_error: BaseException | None = None

    async def disconnect_bounded() -> None:
        async with asyncio.timeout(timeout):
            await client.disconnect()

    disconnect_task = asyncio.create_task(disconnect_bounded())
    while not disconnect_task.done():
        try:
            await asyncio.shield(disconnect_task)
        except asyncio.CancelledError:
            cancelled = True
        except Exception as ex:
            disconnect_error = ex
            break
    try:
        disconnect_task.result()
    except (Exception, asyncio.CancelledError) as ex:
        disconnect_error = ex
    if transport_release.release_is_confirmed(
        disconnect_error,
        connected_before_first_attempt=state.connected_before_first_attempt,
        connected_after_attempt=client.is_connected,
    ):
        disconnect_error = None
    elif disconnect_error is None and client.is_connected:
        disconnect_error = RuntimeError(
            "BLE client remained connected after disconnect returned"
        )
    return cancelled, disconnect_error


async def _disconnect_client(
    owner: AllpowersDeviceClient,
    *,
    failed_client: BleakClient | None = None,
    failed_generation: int | None = None,
    expected_session_generation: int | None = None,
    reconnect_reason: str | None = None,
) -> None:
    cancelled = False
    async with owner._operation_lock:
        if expected_session_generation is not None and (
            not owner._connected
            or owner._active_session_generation != expected_session_generation
        ):
            return
        if reconnect_reason is not None:
            owner._last_error = reconnect_reason
            if owner._disconnect_reason_category is None:
                owner._disconnect_reason_category = {
                    "Settings confirmation unavailable; renewing BLE session": (
                        "settings_recovery"
                    ),
                    "Status poll found disconnected BLE transport": (
                        "unsolicited_disconnect"
                    ),
                }.get(reconnect_reason, "manual")
            owner._request_disconnect(owner._retry_route_generation)
        client = owner._client
        was_connected = owner._connected
        session_was_visible = (
            was_connected or owner._session_hardware_revision is not None
        )
        owner._revoke_hil_grants()
        old_generation = owner._active_session_generation
        if old_generation is None and was_connected and client is failed_client:
            old_generation = failed_generation
        cause = owner._disconnect_reason_category or "unsolicited_disconnect"
        owner._report_pending_observations(disconnected=True)
        owner._disconnect_reason_category = None
        owner._active_session_generation = None
        owner._connected_route = None
        owner._ready_event.clear()
        owner._readiness_changed_event.set()
        owner._hil_status_event.set()
        owner._write_characteristic = None
        owner._connected = False
        owner._connected_monotonic = None
        owner._session_hardware_revision = None
        owner._pending_output_transaction = None
        owner._pending_settings_transaction = None
        owner._output_blocked_until_version = None
        owner._settings_blocked_until_version = None
        owner._initial_settings_keepalive_pending = False
        owner._last_settings_keepalive_attempt_monotonic = None
        owner._status_poll_retry_not_before_monotonic = None
        owner._settings_keepalive_retry_not_before_monotonic = None
        owner._reported_freshness = (False, False)

        refresh_task = owner._refresh_task
        owner._refresh_task = None
        if refresh_task is not None and refresh_task is not asyncio.current_task():
            refresh_task.cancel()

        if was_connected:
            owner._record_disconnected_session(old_generation, cause)
        if session_was_visible:
            owner._emit_update()
        disconnect_error: BaseException | None = None
        if client is not None:
            # Await backend teardown even if it already reports disconnected.
            cancelled, disconnect_error = await _disconnect_transport(
                owner, client, owner._write_timeout()
            )
        if disconnect_error is not None:
            state = (
                owner._transport_release_states.get(id(client))
                if client is not None
                else None
            )
            log_failure = (
                _LOGGER.debug if state is not None and state.retrying else _LOGGER.error
            )
            log_failure(
                "BLE disconnect failed; retaining transport ownership (%s)",
                type(disconnect_error).__name__,
            )
            raise disconnect_error
        if owner._client is client:
            owner._client = None
        if client is not None:
            owner._transport_release_states.pop(id(client), None)
    owner._wake_maintenance_loop()
    if cancelled:
        raise asyncio.CancelledError


def _disconnected_callback(owner: AllpowersDeviceClient, client: BleakClient) -> None:
    del client
    loop = owner._loop
    if loop is None or loop.is_closed():
        return
    route_generation = owner._retry_route_generation
    loop.call_soon_threadsafe(
        owner._request_disconnect,
        route_generation,
    )


def _request_disconnect(owner: AllpowersDeviceClient, after_generation: int) -> None:
    """Wake connection supervision with the current retry route generation."""
    if owner._disconnect_reason_category is None:
        owner._disconnect_reason_category = "unsolicited_disconnect"
    owner._retry_after_route_generation = after_generation
    owner._disconnect_event.set()
    owner._readiness_changed_event.set()


def _request_disconnect_for_session(
    owner: AllpowersDeviceClient,
    generation: int,
    expected_client: BleakClient,
    after_generation: int,
) -> None:
    """Apply a queued disconnect only while its session is still active."""
    if not session_matches(owner, generation, expected_client):
        return
    owner._request_disconnect(after_generation)


def _activate_session_generation(owner: AllpowersDeviceClient) -> int:
    """Bind pre-connect candidates forward and discard prior-session candidates."""
    owner._revoke_hil_grants()
    if owner._pending_model_identity is not None:
        if owner._pending_model_identity_generation is None:
            owner._pending_model_identity_generation = (
                owner._session_generation_counter + 1
            )
        else:
            owner._pending_model_identity = None
            owner._pending_model_identity_generation = None
    owner._session_generation_counter += 1
    owner._session_status_notification_count = 0
    owner._active_session_generation = owner._session_generation_counter
    owner._connected_route = None
    owner._disconnect_reason_category = None
    owner._session_hardware_revision = None
    owner._clear_runtime_status_poll()
    owner._functional_health_generation = None
    owner._functional_health_event.clear()
    owner._decoder = NotificationStreamDecoder()
    owner._ready_event.clear()
    owner._readiness_changed_event.set()
    return owner._session_generation_counter


def _make_disconnected_callback(
    owner: AllpowersDeviceClient,
    generation: int,
) -> Callable[[BleakClient], None]:
    def _callback(client: BleakClient) -> None:
        loop = owner._loop
        if loop is None or loop.is_closed():
            return
        if not session_matches(owner, generation, client):
            return
        route_generation = owner._retry_route_generation
        loop.call_soon_threadsafe(
            _request_disconnect_for_session,
            owner,
            generation,
            client,
            route_generation,
        )

    return _callback


def _make_notification_handler(
    owner: AllpowersDeviceClient,
    generation: int,
    expected_client: BleakClient,
    setup_deadline: RuntimeSetupDeadline | None = None,
) -> Callable[[BleakGATTCharacteristic, bytearray], None]:
    return make_notify_handler(setup_deadline, owner, generation, expected_client)
