"""Bound the shared setup deadline and its session invalidation callback."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import TracebackType
from typing import Protocol, Self, TypeVar

from .const import RUNTIME_GATT_SETUP_TIMEOUT

_CharacteristicT = TypeVar("_CharacteristicT", contravariant=True)


class _NotificationClient(Protocol[_CharacteristicT]):
    @property
    def active_session_generation(self) -> int | None: ...

    @property
    def _client(self) -> object | None: ...

    def _notification_handler(
        self, characteristic: _CharacteristicT, data: bytearray
    ) -> None: ...


class RuntimeSetupDeadline:
    """Cancel runtime GATT setup and revoke authority at one absolute deadline."""

    def __init__(
        self,
        expire: Callable[[], None],
        record_failure: Callable[[], None] | None = None,
        publish_update: Callable[[], None] | None = None,
    ) -> None:
        loop = asyncio.get_running_loop()
        self._loop = loop
        self._deadline = loop.time() + RUNTIME_GATT_SETUP_TIMEOUT
        self._expire_callback = expire
        self._record_failure = record_failure
        self._publish_update = publish_update
        self._active = True
        self._expired = False
        self._timeout = asyncio.timeout_at(self._deadline)
        self._deadline_handle = loop.call_at(self._deadline, self._expire)

    async def __aenter__(self) -> Self:
        await self._timeout.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._active and (
            self._loop.time() >= self._deadline or self._timeout.expired()
        ):
            self._expire()
        self._active = False
        self._deadline_handle.cancel()
        await self._timeout.__aexit__(exc_type, exc_value, traceback)

    @property
    def active(self) -> bool:
        """Whether setup callbacks are still governed by this deadline."""
        return self._active

    @property
    def expired(self) -> bool:
        """Whether expiration has already revoked the setup session."""
        return self._expired

    def _expire(self) -> None:
        """Revoke setup authority once, whether the timer or clock guard wins."""
        if not self._active or self._expired:
            return
        self._expired = True
        self._deadline_handle.cancel()
        self._expire_callback()
        if self._record_failure is not None:
            self._record_failure()
        if self._publish_update is not None:
            self._publish_update()

    def accept_notification(self) -> bool:
        """Reject telemetry when setup has reached its absolute deadline."""
        try:
            self.check()
        except TimeoutError:
            return False
        return True

    def check(self) -> None:
        """Reject progress if a backend suppressed timeout cancellation."""
        if not self._active:
            return
        if (
            self._expired
            or self._loop.time() >= self._deadline
            or self._timeout.expired()
        ):
            self._expire()
            raise TimeoutError("GATT setup deadline expired")

    async def wait(self, operation: Awaitable[None]) -> None:
        """Await one setup operation and reject a late, cancellation-resistant return."""
        try:
            await operation
        except BaseException:
            self.check()
            raise
        self.check()


def make_notify_handler(
    deadline: RuntimeSetupDeadline | None,
    client: _NotificationClient[_CharacteristicT],
    generation: int,
    expected_client: object,
) -> Callable[[_CharacteristicT, bytearray], None]:
    """Guard setup telemetry by both the absolute deadline and session identity."""

    def handler(characteristic: _CharacteristicT, data: bytearray) -> None:
        if deadline is not None and not deadline.accept_notification():
            return
        if not session_matches(client, generation, expected_client):
            return
        client._notification_handler(characteristic, data)

    return handler


def session_matches(
    client: _NotificationClient[_CharacteristicT],
    generation: int,
    expected_client: object,
) -> bool:
    """Whether a callback or write still belongs to the active transport."""
    return (
        generation == client.active_session_generation
        and client._client is expected_client
    )


def check_setup_deadline(deadline: RuntimeSetupDeadline | None) -> None:
    """Expire setup before a write failure publishes runtime side effects."""
    if deadline is not None:
        deadline.check()
