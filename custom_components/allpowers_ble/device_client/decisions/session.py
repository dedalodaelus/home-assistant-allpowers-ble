"""Pure session identity and telemetry freshness decisions for the BLE client."""

from __future__ import annotations

from typing import Protocol


class SessionIdentitySource(Protocol):
    """Minimal live-client state needed to validate a session callback."""

    @property
    def active_session_generation(self) -> int | None: ...

    @property
    def _client(self) -> object | None: ...


def session_matches(
    client: SessionIdentitySource,
    generation: int,
    expected_client: object,
) -> bool:
    """Whether a callback still belongs to the active generation and client."""
    return (
        generation == client.active_session_generation
        and client._client is expected_client
    )


def telemetry_is_fresh(
    received_monotonic: float | None,
    *,
    now: float,
    stale_timeout: float,
) -> bool:
    """Whether telemetry is present and within its configured age bound."""
    return received_monotonic is not None and now - received_monotonic <= stale_timeout


def freshness_state(
    *,
    connected: bool,
    status_monotonic: float | None,
    settings_monotonic: float | None,
    now: float,
    stale_timeout: float,
    settings_stale_timeout: float,
) -> tuple[bool, bool]:
    """Return status/settings freshness for a live session at one clock value."""
    return (
        connected
        and telemetry_is_fresh(
            status_monotonic,
            now=now,
            stale_timeout=stale_timeout,
        ),
        connected
        and telemetry_is_fresh(
            settings_monotonic,
            now=now,
            stale_timeout=settings_stale_timeout,
        ),
    )
