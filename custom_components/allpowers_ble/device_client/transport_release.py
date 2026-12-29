"""Exclusive BLE transport release decisions and bounded retry supervision."""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass, field
from typing import Protocol

from bleak import BleakClient
from bleak.exc import BleakError
from .options import ConnectionOptions

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class TransportReleaseState:
    """Remember evidence from the first release attempt for one BLE client."""

    client: BleakClient
    connected_before_first_attempt: bool | None = None
    retrying: bool = False
    retry_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class _ReleaseOwner(Protocol):
    _transport_release_states: dict[int, TransportReleaseState]
    _client: BleakClient | None
    _runtime_failure_reason: str | None
    _stop_event: asyncio.Event
    _options: ConnectionOptions
    _last_error: str | None

    async def _disconnect_client(self) -> None: ...

    def _emit_update(self) -> None: ...


def release_is_confirmed(
    error: BaseException | None,
    *,
    connected_before_first_attempt: bool,
    connected_after_attempt: bool,
) -> bool:
    """Apply the release policy without treating local flag changes as proof."""
    if connected_after_attempt:
        return False
    if error is None:
        return True
    return isinstance(error, BleakError) and not connected_before_first_attempt


def release_retry_delay(attempt: int, maximum: float) -> float:
    """Return exponential release backoff, capped from the first attempt."""
    attempt = max(0, attempt)
    if maximum <= 1.0:
        return maximum
    # Stop growing the exponent once the configured cap is reached.
    maximum_attempt = math.ceil(math.log2(maximum))
    return min(2.0 ** min(attempt, maximum_attempt), maximum)


def state_for(owner: _ReleaseOwner, client: BleakClient) -> TransportReleaseState:
    """Return the persistent release evidence for this client object."""
    states = owner._transport_release_states
    state = states.get(id(client))
    if state is None or state.client is not client:
        state = TransportReleaseState(client)
        states[id(client)] = state
    return state


def uncertain_release_is_retryable(owner: _ReleaseOwner) -> bool:
    """Whether the retained, locally down transport may safely be retried."""
    client = owner._client
    return (
        client is not None
        and not client.is_connected
        and owner._runtime_failure_reason is None
        and not owner._stop_event.is_set()
    )


async def release_with_retries(owner: _ReleaseOwner) -> None:
    """Retry uncertain cleanup while keeping the original transport reserved."""
    client = owner._client
    state = state_for(owner, client) if client is not None else None
    retry_lock = state.retry_lock if state is not None else asyncio.Lock()
    async with retry_lock:
        retrying = False
        attempt = 0
        try:
            while True:
                try:
                    await owner._disconnect_client()
                    return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    if not uncertain_release_is_retryable(owner):
                        raise
                    if not retrying:
                        retrying = True
                        if state is None:
                            client = owner._client
                            assert client is not None
                            state = state_for(owner, client)
                        state.retrying = True
                        owner._last_error = "BLE transport release is pending"
                        owner._emit_update()
                        _LOGGER.warning("Retrying uncertain BLE transport release")
                    delay = release_retry_delay(
                        attempt,
                        owner._options.reconnect_max_delay,
                    )
                    attempt += 1
                    try:
                        await asyncio.wait_for(
                            owner._stop_event.wait(),
                            timeout=delay,
                        )
                    except TimeoutError:
                        continue
                    # Shutdown gets one final cleanup attempt, then its result is
                    # returned to async_stop so unload can preserve ownership.
                    await owner._disconnect_client()
                    return
        finally:
            if retrying:
                assert state is not None
                state.retrying = False
                owner._emit_update()
                _LOGGER.info("Uncertain BLE transport release retry ended")
