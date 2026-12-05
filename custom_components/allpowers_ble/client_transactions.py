"""Pure transaction data and confirmation decisions for the BLE client.

This module intentionally has no Home Assistant or BLE transport dependency.
The client remains the sole owner of transaction state and applies decisions
while holding its operation lock or in its generation-bound notification
callback.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum, auto
from typing import TYPE_CHECKING
from typing import Any, Generic, Self, TypeVar, overload

if TYPE_CHECKING:
    from .protocol import SettingsData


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

    def with_phase(self, phase: TransactionPhase) -> Self:
        """Return this transaction with a new pure decision phase."""
        return replace(self, phase=phase)


_TransactionT = TypeVar("_TransactionT")


@dataclass(frozen=True, slots=True)
class ConfirmationDecision(Generic[_TransactionT]):
    """State transition selected from one packet and a pending transaction."""

    event: str | None
    reason: str | None
    transaction: _TransactionT | None
    timed_out: bool = False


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
        return ConfirmationDecision("transaction_abandoned", "session_changed", None)
    if now > transaction.confirm_deadline_monotonic:
        return ConfirmationDecision(
            "transaction_timed_out", "telemetry_after_deadline", None, timed_out=True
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
                "transaction_confirmed", "matching_validated_telemetry", None
            )
        return ConfirmationDecision(None, None, transaction)

    if transaction.phase is TransactionPhase.CONFIRMED:
        return ConfirmationDecision(
            "telemetry_mismatch",
            "unconfirmed_or_contradictory",
            transaction.with_phase(TransactionPhase.SENDING),
        )
    return ConfirmationDecision(
        "telemetry_mismatch", "unconfirmed_or_contradictory", transaction
    )
