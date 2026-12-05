"""Pure transaction decision tests without importing Home Assistant."""

from __future__ import annotations

import builtins
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys

import pytest


def load_transactions_module(monkeypatch: pytest.MonkeyPatch) -> object:
    source = (
        Path(__file__).parents[1]
        / "custom_components"
        / "allpowers_ble"
        / "client_transactions.py"
    )
    module_name = "isolated_client_transactions"
    spec = spec_from_file_location(module_name, source)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    original_import = builtins.__import__

    def reject_home_assistant(name: str, *args: object, **kwargs: object) -> object:
        if name == "homeassistant" or name.startswith("homeassistant."):
            raise AssertionError(f"unexpected Home Assistant import: {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_home_assistant)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(module_name, None)
    return module


def make_pending(module: object, phase_name: str = "AWAITING_CONFIRMATION") -> object:
    phase = getattr(module.TransactionPhase, phase_name)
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
