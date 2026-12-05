"""Bound the shared setup deadline and its session invalidation callback."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import TracebackType
from typing import Self

from .const import RUNTIME_GATT_SETUP_TIMEOUT


class RuntimeSetupDeadline:
    """Cancel runtime GATT setup and revoke authority at one absolute deadline."""

    def __init__(self, expire: Callable[[], None]) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + RUNTIME_GATT_SETUP_TIMEOUT
        self._timeout = asyncio.timeout_at(deadline)
        self._deadline_handle = loop.call_at(deadline, expire)

    async def __aenter__(self) -> Self:
        await self._timeout.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._deadline_handle.cancel()
        await self._timeout.__aexit__(exc_type, exc_value, traceback)

    def check(self) -> None:
        """Reject progress if a backend suppressed timeout cancellation."""
        if self._timeout.expired():
            raise TimeoutError("GATT setup deadline expired")

    async def wait(self, operation: Awaitable[None]) -> None:
        """Await one setup operation and reject a late, cancellation-resistant return."""
        try:
            await operation
        except BaseException:
            self.check()
            raise
        self.check()
