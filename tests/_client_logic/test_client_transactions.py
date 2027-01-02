"""Pure transaction decision tests without importing Home Assistant."""

from __future__ import annotations

import builtins
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType
from typing import Literal, Protocol, TypedDict, Unpack, runtime_checkable

import pytest


@runtime_checkable
class _EnumValue(Protocol):
    name: str


class _TransactionPhases(Protocol):
    SENDING: _EnumValue
    AWAITING_CONFIRMATION: _EnumValue
    CONFIRMED: _EnumValue


class _TransactionEnds(Protocol):
    CONFIRMED: _EnumValue
    TIMED_OUT: _EnumValue
    SESSION_ENDED: _EnumValue
    WRITE_FAILED: _EnumValue


class _SnapshotReadinessValues(Protocol):
    READY: _EnumValue
    DISCONNECTED: _EnumValue
    CONFIRMATION_PENDING: _EnumValue
    CONFIRMATION_TIMED_OUT: _EnumValue
    AMBIGUOUS_STATE: _EnumValue
    STALE_TELEMETRY: _EnumValue


class _PendingOutput(Protocol):
    session_generation: int
    source_version: int
    target_dc: bool
    target_ac: bool
    target_light: bool
    sent_monotonic: float
    confirm_deadline_monotonic: float
    phase: _EnumValue
    observation_id: str | None

    def with_phase(self, phase: _EnumValue) -> _PendingOutput: ...


class _PendingOutputConstructor(Protocol):
    def __call__(
        self,
        *,
        session_generation: int,
        source_version: int,
        target_dc: bool,
        target_ac: bool,
        target_light: bool,
        sent_monotonic: float,
        confirm_deadline_monotonic: float,
        phase: _EnumValue,
        observation_id: str | None = None,
    ) -> _PendingOutput: ...


class _ConfirmationDecision(Protocol):
    event: str | None
    reason: str | None
    transaction: _PendingOutput | None
    timed_out: bool
    end: _EnumValue | None
    contradicted: bool


class _SnapshotReadinessDecision(Protocol):
    readiness: _EnumValue
    pending_transaction: _PendingOutput | None
    blocked_until_version: int | None


class _SnapshotReadinessInputs(TypedDict):
    connected: bool
    disconnecting: bool
    now: float | None
    pending_transaction: _PendingOutput | None
    blocked_until_version: int | None
    current_version: int
    snapshot_available: bool
    snapshot_monotonic: float | None
    stale_timeout: float


class _SnapshotReadinessOverrides(TypedDict, total=False):
    connected: bool
    disconnecting: bool
    now: float | None
    pending_transaction: _PendingOutput | None
    blocked_until_version: int | None
    current_version: int
    snapshot_available: bool
    snapshot_monotonic: float | None
    stale_timeout: float


@runtime_checkable
class _TransactionsModule(Protocol):
    TransactionPhase: _TransactionPhases
    TransactionEnd: _TransactionEnds
    SnapshotReadiness: _SnapshotReadinessValues
    PendingOutputTransaction: _PendingOutputConstructor
    CONFIRMATION_DEADLINE_NOT_STARTED: float

    def decide_confirmation(
        self,
        transaction: _PendingOutput,
        *,
        active_generation: int | None,
        now: float,
        packet_version: int,
        packet_valid: bool,
        target_matches: bool,
    ) -> _ConfirmationDecision: ...

    def decide_snapshot_readiness(
        self,
        *,
        connected: bool,
        disconnecting: bool,
        now: float | None,
        pending_transaction: _PendingOutput | None,
        blocked_until_version: int | None,
        current_version: int,
        snapshot_available: bool,
        snapshot_monotonic: float | None,
        stale_timeout: float,
    ) -> _SnapshotReadinessDecision: ...

    def snapshot_readiness_message(
        self,
        readiness: _EnumValue,
        *,
        snapshot_kind: Literal["output", "settings"],
    ) -> str: ...


def load_transactions_module(
    monkeypatch: pytest.MonkeyPatch,
) -> _TransactionsModule:
    source = (
        Path(__file__).parents[2]
        / "custom_components"
        / "allpowers_ble"
        / "device_client"
        / "decisions"
        / "transactions.py"
    )
    module_name = (
        "custom_components.allpowers_ble.device_client.decisions._isolated_transactions"
    )
    spec = spec_from_file_location(module_name, source)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    original_import = builtins.__import__

    def reject_home_assistant(
        name: str,
        globals: dict[str, object] | None = None,
        locals: dict[str, object] | None = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> ModuleType:
        if name == "homeassistant" or name.startswith("homeassistant."):
            raise AssertionError(f"unexpected Home Assistant import: {name}")
        imported = original_import(name, globals, locals, fromlist, level)
        if not isinstance(imported, ModuleType):
            raise TypeError("test import hook expected a module result")
        return imported

    monkeypatch.setattr(builtins, "__import__", reject_home_assistant)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(module_name, None)
    assert isinstance(module, _TransactionsModule)
    return module


def _phase(module: _TransactionsModule, name: str) -> _EnumValue:
    value = getattr(module.TransactionPhase, name)
    assert isinstance(value, _EnumValue)
    return value


def _readiness(module: _TransactionsModule, name: str) -> _EnumValue:
    value = getattr(module.SnapshotReadiness, name)
    assert isinstance(value, _EnumValue)
    return value


def make_pending(
    module: _TransactionsModule,
    phase_name: str = "AWAITING_CONFIRMATION",
) -> _PendingOutput:
    phase = _phase(module, phase_name)
    return module.PendingOutputTransaction(
        session_generation=7,
        source_version=10,
        target_dc=True,
        target_ac=False,
        target_light=True,
        sent_monotonic=20.0,
        confirm_deadline_monotonic=30.0,
        phase=phase,
    )


def decide_snapshot(
    module: _TransactionsModule,
    **overrides: Unpack[_SnapshotReadinessOverrides],
) -> _SnapshotReadinessDecision:
    inputs: _SnapshotReadinessInputs = {
        "connected": True,
        "disconnecting": False,
        "now": 30.0,
        "pending_transaction": None,
        "blocked_until_version": None,
        "current_version": 11,
        "snapshot_available": True,
        "snapshot_monotonic": 20.0,
        "stale_timeout": 10.0,
    }
    inputs.update(overrides)
    return module.decide_snapshot_readiness(**inputs)


@pytest.mark.parametrize(
    ("generation", "now", "expected_event", "timed_out"),
    [
        (8, 25.0, "transaction_abandoned", False),
        (7, 30.01, "transaction_timed_out", True),
    ],
)
def test_generation_or_deadline_takes_precedence_over_matching_packet(
    generation: int,
    now: float,
    expected_event: str,
    timed_out: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)
    decision = module.decide_confirmation(
        make_pending(module),
        active_generation=generation,
        now=now,
        packet_version=11,
        packet_valid=True,
        target_matches=True,
    )

    assert decision.event == expected_event
    assert decision.transaction is None
    assert decision.timed_out is timed_out
    assert decision.end is (
        module.TransactionEnd.SESSION_ENDED
        if expected_event == "transaction_abandoned"
        else module.TransactionEnd.TIMED_OUT
    )


def test_matching_notification_during_send_is_retained_until_submission_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)
    decision = module.decide_confirmation(
        make_pending(module, "SENDING"),
        active_generation=7,
        now=25.0,
        packet_version=11,
        packet_valid=True,
        target_matches=True,
    )

    assert decision.event == "telemetry_match_pending_submission"
    assert decision.transaction is not None
    assert decision.transaction.phase is module.TransactionPhase.CONFIRMED


def test_sending_transaction_has_no_confirmation_deadline_yet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)
    pending = make_pending(module, "SENDING")
    pending = module.PendingOutputTransaction(
        session_generation=pending.session_generation,
        source_version=pending.source_version,
        target_dc=pending.target_dc,
        target_ac=pending.target_ac,
        target_light=pending.target_light,
        sent_monotonic=pending.sent_monotonic,
        confirm_deadline_monotonic=module.CONFIRMATION_DEADLINE_NOT_STARTED,
        phase=pending.phase,
    )

    decision = module.decide_confirmation(
        pending,
        active_generation=7,
        now=10_000.0,
        packet_version=11,
        packet_valid=True,
        target_matches=True,
    )

    assert pending.confirm_deadline_monotonic == float("inf")
    assert decision.event == "telemetry_match_pending_submission"
    assert decision.transaction is not None
    assert decision.transaction.phase is module.TransactionPhase.CONFIRMED


def test_only_new_valid_matching_notification_confirms_submitted_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)
    pending = make_pending(module)
    stale = module.decide_confirmation(
        pending,
        active_generation=7,
        now=25.0,
        packet_version=10,
        packet_valid=True,
        target_matches=True,
    )
    invalid = module.decide_confirmation(
        pending,
        active_generation=7,
        now=25.0,
        packet_version=11,
        packet_valid=False,
        target_matches=True,
    )
    matching = module.decide_confirmation(
        pending,
        active_generation=7,
        now=25.0,
        packet_version=11,
        packet_valid=True,
        target_matches=True,
    )

    assert stale.transaction == pending
    assert invalid.transaction == pending
    assert stale.event == invalid.event == "telemetry_mismatch"
    assert matching.event == "transaction_confirmed"
    assert matching.transaction is None
    assert matching.end is module.TransactionEnd.CONFIRMED
    assert stale.contradicted is False
    assert invalid.contradicted is False

    contradictory = module.decide_confirmation(
        pending,
        active_generation=7,
        now=25.0,
        packet_version=11,
        packet_valid=True,
        target_matches=False,
    )
    assert contradictory.contradicted is True
    assert contradictory.end is None


def test_contradiction_after_early_match_reopens_confirmation_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)
    decision = module.decide_confirmation(
        make_pending(module, "CONFIRMED"),
        active_generation=7,
        now=25.0,
        packet_version=12,
        packet_valid=True,
        target_matches=False,
    )

    assert decision.event == "telemetry_mismatch"
    assert decision.transaction is not None
    assert decision.transaction.phase is module.TransactionPhase.SENDING
    assert decision.contradicted is True


def test_matching_packet_after_early_match_keeps_confirmation_for_write_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)
    pending = make_pending(module, "CONFIRMED")
    decision = module.decide_confirmation(
        pending,
        active_generation=7,
        now=30.0,
        packet_version=11,
        packet_valid=True,
        target_matches=True,
    )

    assert decision.event is None
    assert decision.transaction is pending


def test_module_imports_without_home_assistant_or_package_import_barrier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)

    assert module.TransactionPhase.AWAITING_CONFIRMATION.name == "AWAITING_CONFIRMATION"


def test_snapshot_readiness_preserves_disconnect_and_pending_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)
    pending = make_pending(module)

    disconnected = decide_snapshot(
        module,
        connected=False,
        pending_transaction=pending,
    )
    disconnecting = decide_snapshot(
        module,
        disconnecting=True,
        pending_transaction=pending,
    )
    awaiting = decide_snapshot(
        module,
        now=30.0,
        pending_transaction=pending,
    )

    assert disconnected.readiness is module.SnapshotReadiness.DISCONNECTED
    assert disconnecting.readiness is module.SnapshotReadiness.DISCONNECTED
    assert awaiting.readiness is module.SnapshotReadiness.CONFIRMATION_PENDING
    assert awaiting.pending_transaction is pending


def test_snapshot_timeout_returns_client_owned_state_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)
    pending = make_pending(module)

    decision = decide_snapshot(
        module,
        now=30.01,
        pending_transaction=pending,
        current_version=14,
    )

    assert decision.readiness is module.SnapshotReadiness.CONFIRMATION_TIMED_OUT
    assert decision.pending_transaction is pending
    assert decision.blocked_until_version == 15


def test_snapshot_readiness_requires_time_for_a_connected_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)

    with pytest.raises(ValueError, match="Monotonic time is required"):
        decide_snapshot(module, now=None)


@pytest.mark.parametrize(
    ("readiness_name", "snapshot_kind", "expected"),
    [
        (
            "DISCONNECTED",
            "output",
            "A fresh status snapshot is required before changing outputs",
        ),
        (
            "CONFIRMATION_PENDING",
            "settings",
            "Settings command confirmation is pending; wait for a settings update",
        ),
        (
            "CONFIRMATION_TIMED_OUT",
            "output",
            "Output command confirmation timed out; wait for a fresh status update",
        ),
        (
            "AMBIGUOUS_STATE",
            "settings",
            "Settings command state is ambiguous; wait for a fresh settings update",
        ),
        (
            "STALE_TELEMETRY",
            "output",
            "A fresh status snapshot is required before changing outputs",
        ),
    ],
)
def test_snapshot_readiness_message_preserves_client_error_text(
    readiness_name: str,
    snapshot_kind: Literal["output", "settings"],
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)

    message = module.snapshot_readiness_message(
        getattr(module.SnapshotReadiness, readiness_name),
        snapshot_kind=snapshot_kind,
    )

    assert message == expected


def test_snapshot_readiness_message_rejects_ready_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)

    with pytest.raises(ValueError, match="ready snapshot"):
        module.snapshot_readiness_message(
            module.SnapshotReadiness.READY,
            snapshot_kind="output",
        )


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        (
            {"blocked_until_version": 12, "current_version": 11},
            "AMBIGUOUS_STATE",
        ),
        ({"snapshot_available": False}, "STALE_TELEMETRY"),
        ({"snapshot_monotonic": None}, "STALE_TELEMETRY"),
        ({"snapshot_monotonic": 19.99}, "STALE_TELEMETRY"),
        ({"snapshot_monotonic": 20.0}, "READY"),
    ],
)
def test_snapshot_readiness_checks_ambiguity_and_freshness(
    overrides: _SnapshotReadinessOverrides,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_transactions_module(monkeypatch)

    decision = decide_snapshot(module, **overrides)

    assert decision.readiness.name == expected
