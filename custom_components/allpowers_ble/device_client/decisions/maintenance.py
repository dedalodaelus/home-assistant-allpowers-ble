"""Pure maintenance and keepalive deadline decisions for the BLE client."""

from __future__ import annotations

import math
from .session import telemetry_is_fresh

from enum import Enum, auto


class WatchdogKind(Enum):
    """The maintenance watchdog that has expired, if any."""

    TRANSPORT = auto()
    TELEMETRY = auto()


class KeepaliveRecoveryAction(Enum):
    """The selected recovery step after settings state is unavailable."""

    NONE = auto()
    RECONNECT = auto()
    REQUEST_STATUS = auto()


def expired_watchdog_kind(
    *,
    now: float,
    watchdog_timeout: float,
    last_packet_monotonic: float | None,
    status_monotonic: float | None,
    connected_monotonic: float | None,
) -> WatchdogKind | None:
    """Classify the first expired watchdog, preserving transport priority."""
    packet_reference = last_packet_monotonic or connected_monotonic
    if packet_reference is not None and now - packet_reference > watchdog_timeout:
        return WatchdogKind.TRANSPORT

    status_reference = status_monotonic or connected_monotonic
    if status_reference is not None and now - status_reference > watchdog_timeout:
        return WatchdogKind.TELEMETRY

    return None


def settings_keepalive_recovery_action(
    *,
    session_current: bool,
    keepalive_capable: bool,
    authorization_pending: bool,
    now: float,
    last_keepalive_monotonic: float | None,
    settings_monotonic: float | None,
    connected_monotonic: float | None,
    keepalive_interval: float,
    has_settings: bool,
    settings_fresh: bool | None = None,
    settings_stale_timeout: float,
    has_pending_settings_transaction: bool,
    settings_confirmation_blocked: bool,
) -> KeepaliveRecoveryAction:
    """Choose whether recovery should stop, poll status, or renew the session."""
    if not session_current:
        return KeepaliveRecoveryAction.NONE
    if not keepalive_capable and not authorization_pending:
        return KeepaliveRecoveryAction.NONE

    reference = last_keepalive_monotonic or settings_monotonic or connected_monotonic
    settings_are_stale_or_missing = (
        not has_settings
        or settings_monotonic is None
        or not (
            settings_fresh
            if settings_fresh is not None
            else telemetry_is_fresh(
                settings_monotonic, now=now, stale_timeout=settings_stale_timeout
            )
        )
    )
    confirmation_is_unavailable = (
        has_pending_settings_transaction or settings_confirmation_blocked
    )
    if (
        reference is not None
        and now - reference >= keepalive_interval
        and (
            keepalive_capable
            or settings_are_stale_or_missing
            or confirmation_is_unavailable
        )
    ):
        return KeepaliveRecoveryAction.RECONNECT
    return KeepaliveRecoveryAction.REQUEST_STATUS


def settings_keepalive_authorization_pending(
    *,
    supported: bool,
    identity: str | None,
    identity_conflicted: bool,
    session_hardware_revision_present: bool,
    verified_revision_candidate: bool,
) -> bool:
    """Whether a supported candidate still needs current-session identity."""
    if not supported:
        return False
    if identity_conflicted or identity is None:
        return True
    return not session_hardware_revision_present and verified_revision_candidate


def settings_keepalive_deadline(
    *,
    enabled: bool,
    keepalive_capable: bool,
    authorization_pending: bool,
    initial_keepalive_pending: bool,
    has_settings: bool,
    settings_monotonic: float | None,
    now: float,
    settings_stale_timeout: float,
    last_keepalive_monotonic: float | None,
    connected_monotonic: float | None,
    keepalive_interval: float,
    retry_not_before_monotonic: float | None,
) -> float | None:
    """Select the same initial, periodic, and retry-bounded keepalive deadline."""
    if not enabled or (not keepalive_capable and not authorization_pending):
        return None

    should_send_initial = (
        initial_keepalive_pending
        and has_settings
        and settings_monotonic is not None
        and telemetry_is_fresh(
            settings_monotonic, now=now, stale_timeout=settings_stale_timeout
        )
    )
    if should_send_initial:
        assert settings_monotonic is not None
        deadline = settings_monotonic
    else:
        reference = (
            last_keepalive_monotonic or settings_monotonic or connected_monotonic
        )
        if reference is None:
            return None
        deadline = reference + keepalive_interval

    if retry_not_before_monotonic is not None:
        return max(deadline, retry_not_before_monotonic)
    return deadline


def next_maintenance_deadline(
    *,
    now: float,
    watchdog_timeout: float,
    status_monotonic: float | None,
    last_packet_monotonic: float | None,
    connected_monotonic: float | None,
    last_status_request_monotonic: float | None,
    status_interval: float,
    status_retry_not_before_monotonic: float | None,
    keepalive_deadline: float | None,
    stale_timeout: float,
    settings_monotonic: float | None,
    settings_stale_timeout: float,
    confirmation_deadlines: tuple[float, ...] = (),
    status_polling: bool = True,
) -> float:
    """Select the next watchdog, poll, keepalive, freshness, or confirmation deadline."""
    deadlines: list[float] = []

    status_reference = status_monotonic or connected_monotonic
    if status_reference is not None:
        deadlines.append(status_reference + watchdog_timeout)

    packet_reference = last_packet_monotonic or connected_monotonic
    if packet_reference is not None:
        deadlines.append(packet_reference + watchdog_timeout)

    if status_polling:
        if last_status_request_monotonic is None:
            status_deadline = now
        else:
            status_deadline = last_status_request_monotonic + status_interval
        if status_retry_not_before_monotonic is not None:
            status_deadline = max(status_deadline, status_retry_not_before_monotonic)
        deadlines.append(status_deadline)

    if keepalive_deadline is not None:
        deadlines.append(keepalive_deadline)

    if status_monotonic is not None:
        status_freshness_deadline = status_monotonic + stale_timeout
        if now <= status_freshness_deadline:
            deadlines.append(status_freshness_deadline)

    if settings_monotonic is not None:
        settings_freshness_deadline = settings_monotonic + settings_stale_timeout
        if now <= settings_freshness_deadline:
            deadlines.append(settings_freshness_deadline)

    deadlines.extend(
        deadline for deadline in confirmation_deadlines if math.isfinite(deadline)
    )

    return min(deadlines, default=now + watchdog_timeout)
