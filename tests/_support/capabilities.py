"""Shared diagnostic summaries for capability endpoint test doubles."""

from __future__ import annotations

from custom_components.allpowers_ble.device_client.models import (
    DiagnosticReading,
    DiagnosticRoute,
    DiagnosticSession,
    DiagnosticSummary,
    DiagnosticTelemetry,
    Route,
)


def capability_summary(
    *,
    generation: int | None,
    logical_connected: bool,
    transport_connected: bool,
    status_fresh: bool,
    settings_fresh: bool,
    route: Route | None,
    status_notifications: int | None,
    pending: bool = False,
) -> DiagnosticSummary:
    """Build the real immutable client summary contract from explicit facts."""
    return DiagnosticSummary(
        sampled_monotonic=100.0,
        session=DiagnosticSession(
            generation=generation,
            logical_connected=logical_connected,
            transport_connected=transport_connected,
            status_notifications_in_session=status_notifications,
        ),
        route=DiagnosticRoute(
            state="verified" if route is not None else "none",
            observed_route=route,
        ),
        telemetry=DiagnosticTelemetry(
            status=DiagnosticReading(
                "current_session_fresh" if status_fresh else "current_session_stale"
            ),
            settings=DiagnosticReading(
                "current_session_fresh" if settings_fresh else "current_session_stale"
            ),
        ),
        pending_operation=pending,
    )
