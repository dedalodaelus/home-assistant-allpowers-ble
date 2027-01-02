"""Pure transaction data and confirmation decisions for the BLE client.

This module intentionally has no Home Assistant or BLE transport dependency.
The client remains the sole owner of transaction state and applies decisions
while holding its operation lock, in its generation-bound notification callback,
or synchronously from the maintenance loop.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum, StrEnum, auto
from typing import TYPE_CHECKING, Literal, Protocol
from typing import Any, Generic, Self, TypeVar, overload
from .session import telemetry_is_fresh

CONFIRMATION_DEADLINE_NOT_STARTED = float("inf")

if TYPE_CHECKING:
    from collections.abc import Callable

    from ...protocol import SettingsData, StatusData
    from ...protocol.errors import StateRejectionReason


class TransactionPhase(Enum):
    """Separate transport submission from observed device-state convergence."""

    SENDING = auto()
    AWAITING_CONFIRMATION = auto()
    CONFIRMED = auto()


@dataclass(frozen=True, slots=True)
class PendingOutputTransaction:
    """Requested outputs, never a confirmed snapshot or dependent write base."""

    session_generation: int
    source_version: int
    target_dc: bool
    target_ac: bool
    target_light: bool
    sent_monotonic: float
    confirm_deadline_monotonic: float
    phase: TransactionPhase = TransactionPhase.AWAITING_CONFIRMATION
    observation_id: str | None = None
    target_preserved_flags: int = 0
    # Without an issuing profile no telemetry can confirm the command.
    issuing_profile: str | None = None
    candidate_validator: Callable[[str, StatusData], bool] | None = None
    listener: TransactionListener | None = field(
        default=None, compare=False, repr=False
    )

    def with_phase(self, phase: TransactionPhase) -> Self:
        """Return this transaction with a new pure decision phase."""
        return replace(self, phase=phase)


@dataclass(frozen=True, slots=True)
class PendingSettingsTransaction:
    """Requested settings, never a confirmed snapshot or keepalive payload."""

    session_generation: int
    source_version: int
    target: SettingsData
    sent_monotonic: float
    confirm_deadline_monotonic: float
    phase: TransactionPhase = TransactionPhase.AWAITING_CONFIRMATION
    observation_id: str | None = None
    listener: TransactionListener | None = field(
        default=None, compare=False, repr=False
    )

    def with_phase(self, phase: TransactionPhase) -> Self:
        """Return this transaction with a new pure decision phase."""
        return replace(self, phase=phase)


_TransactionT = TypeVar("_TransactionT")


class TransactionEnd(StrEnum):
    """Single terminal result delivered to a command listener."""

    CONFIRMED = "confirmed"
    TIMED_OUT = "timed_out"
    SESSION_ENDED = "session_ended"
    WRITE_FAILED = "write_failed"


class TransactionListener(Protocol):
    """Receive non-owning command completion events from a transaction."""

    def telemetry_contradicted(self) -> None: ...

    def finished(self, end: TransactionEnd) -> None: ...


@dataclass(frozen=True, slots=True)
class ConfirmationDecision(Generic[_TransactionT]):
    """State transition selected from one packet and a pending transaction."""

    event: str | None
    reason: str | None
    transaction: _TransactionT | None
    timed_out: bool = False
    end: TransactionEnd | None = None
    contradicted: bool = False


class SnapshotReadiness(Enum):
    """Pure preconditions for using a telemetry snapshot as a write base."""

    READY = auto()
    DISCONNECTED = auto()
    CONFIRMATION_PENDING = auto()
    CONFIRMATION_TIMED_OUT = auto()
    AMBIGUOUS_STATE = auto()
    STALE_TELEMETRY = auto()


SNAPSHOT_REJECTION_REASONS: dict[SnapshotReadiness, StateRejectionReason] = {
    SnapshotReadiness.DISCONNECTED: "disconnected",
    SnapshotReadiness.CONFIRMATION_PENDING: "confirmation_pending",
    SnapshotReadiness.CONFIRMATION_TIMED_OUT: "confirmation_timed_out",
    SnapshotReadiness.AMBIGUOUS_STATE: "ambiguous_state",
    SnapshotReadiness.STALE_TELEMETRY: "stale_telemetry",
}


@dataclass(frozen=True, slots=True)
class SnapshotReadinessDecision:
    """Snapshot guard result and any timeout transition for the client to apply."""

    readiness: SnapshotReadiness
    pending_transaction: (
        PendingOutputTransaction | PendingSettingsTransaction | None
    ) = None
    blocked_until_version: int | None = None


def decide_snapshot_readiness(
    *,
    connected: bool,
    disconnecting: bool,
    now: float | None,
    pending_transaction: PendingOutputTransaction | PendingSettingsTransaction | None,
    blocked_until_version: int | None,
    current_version: int,
    snapshot_available: bool,
    snapshot_monotonic: float | None,
    stale_timeout: float,
) -> SnapshotReadinessDecision:
    """Decide whether telemetry is an authoritative base for a dependent write.

    This function reports state transitions but never mutates the client-owned
    transaction, version, or connection state.
    """
    if not connected or disconnecting:
        return SnapshotReadinessDecision(SnapshotReadiness.DISCONNECTED)
    if now is None:
        raise ValueError("Monotonic time is required for a connected snapshot")

    if pending_transaction is not None:
        if now <= pending_transaction.confirm_deadline_monotonic:
            return SnapshotReadinessDecision(
                SnapshotReadiness.CONFIRMATION_PENDING,
                pending_transaction=pending_transaction,
            )
        return SnapshotReadinessDecision(
            SnapshotReadiness.CONFIRMATION_TIMED_OUT,
            pending_transaction=pending_transaction,
            blocked_until_version=current_version + 1,
        )

    if blocked_until_version is not None and current_version < blocked_until_version:
        return SnapshotReadinessDecision(SnapshotReadiness.AMBIGUOUS_STATE)

    if (
        not snapshot_available
        or snapshot_monotonic is None
        or not telemetry_is_fresh(
            snapshot_monotonic, now=now, stale_timeout=stale_timeout
        )
    ):
        return SnapshotReadinessDecision(SnapshotReadiness.STALE_TELEMETRY)

    return SnapshotReadinessDecision(SnapshotReadiness.READY)


def snapshot_readiness_message(
    readiness: SnapshotReadiness,
    *,
    snapshot_kind: Literal["output", "settings"],
) -> str:
    """Describe a rejected snapshot without depending on client exceptions."""
    is_output = snapshot_kind == "output"
    subject = "Output" if is_output else "Settings"
    snapshot_type = "status" if is_output else "settings"
    write_target = "outputs" if is_output else "settings"
    if readiness in {
        SnapshotReadiness.DISCONNECTED,
        SnapshotReadiness.STALE_TELEMETRY,
    }:
        return f"A fresh {snapshot_type} snapshot is required before changing {write_target}"
    if readiness is SnapshotReadiness.CONFIRMATION_PENDING:
        return f"{subject} command confirmation is pending; wait for a {snapshot_type} update"
    if readiness is SnapshotReadiness.CONFIRMATION_TIMED_OUT:
        return f"{subject} command confirmation timed out; wait for a fresh {snapshot_type} update"
    if readiness is SnapshotReadiness.AMBIGUOUS_STATE:
        return f"{subject} command state is ambiguous; wait for a fresh {snapshot_type} update"
    raise ValueError("A ready snapshot has no rejection message")


@overload
def decide_confirmation(
    transaction: PendingOutputTransaction,
    *,
    active_generation: int | None,
    now: float,
    packet_version: int,
    packet_valid: bool,
    target_matches: bool,
) -> ConfirmationDecision[PendingOutputTransaction]: ...


@overload
def decide_confirmation(
    transaction: PendingSettingsTransaction,
    *,
    active_generation: int | None,
    now: float,
    packet_version: int,
    packet_valid: bool,
    target_matches: bool,
) -> ConfirmationDecision[PendingSettingsTransaction]: ...


def decide_confirmation(
    transaction: PendingOutputTransaction | PendingSettingsTransaction,
    *,
    active_generation: int | None,
    now: float,
    packet_version: int,
    packet_valid: bool,
    target_matches: bool,
) -> ConfirmationDecision[Any]:
    """Return the existing transaction transition for one decoded packet.

    The packet version, generation, semantic validity, and target comparison
    are explicit inputs so this decision cannot read mutable client state.
    """
    if transaction.session_generation != active_generation:
        return ConfirmationDecision(
            "transaction_abandoned",
            "session_changed",
            None,
            end=TransactionEnd.SESSION_ENDED,
        )
    if now > transaction.confirm_deadline_monotonic:
        return ConfirmationDecision(
            "transaction_timed_out",
            "telemetry_after_deadline",
            None,
            timed_out=True,
            end=TransactionEnd.TIMED_OUT,
        )

    if packet_version > transaction.source_version and packet_valid and target_matches:
        if transaction.phase is TransactionPhase.SENDING:
            return ConfirmationDecision(
                "telemetry_match_pending_submission",
                "matching_validated_telemetry",
                transaction.with_phase(TransactionPhase.CONFIRMED),
            )
        if transaction.phase is TransactionPhase.AWAITING_CONFIRMATION:
            return ConfirmationDecision(
                "transaction_confirmed",
                "matching_validated_telemetry",
                None,
                end=TransactionEnd.CONFIRMED,
            )
        return ConfirmationDecision(None, None, transaction)

    if transaction.phase is TransactionPhase.CONFIRMED:
        return ConfirmationDecision(
            "telemetry_mismatch",
            "unconfirmed_or_contradictory",
            transaction.with_phase(TransactionPhase.SENDING),
            contradicted=packet_version > transaction.source_version and packet_valid,
        )
    is_contradicted = packet_version > transaction.source_version and packet_valid
    return ConfirmationDecision(
        "telemetry_mismatch",
        "unconfirmed_or_contradictory",
        transaction,
        contradicted=is_contradicted,
    )
