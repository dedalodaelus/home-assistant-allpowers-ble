"""Bounded command execution that awaits existing telemetry transactions."""

from __future__ import annotations

import asyncio
from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Any, cast

from . import commands, transactions
from .decisions.transactions import TransactionEnd
from .model_support import ModelFeature
from .models import CommandUnconfirmedError, WriteNotAttemptedError
from ..protocol import WorkMode

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


class ConfirmedOutcome(StrEnum):
    """Successful outcomes for an explicitly confirmed command."""

    CONFIRMED = "confirmed"
    ALREADY_SATISFIED = "already_satisfied"


class _Listener:
    """One-shot bridge from a client transaction to its caller."""

    def __init__(self) -> None:
        self.event = asyncio.Event()
        self.end: TransactionEnd | None = None
        self.contradicted = False

    def telemetry_contradicted(self) -> None:
        self.contradicted = True

    def finished(self, end: TransactionEnd) -> None:
        if self.end is None:
            self.end = end
            self.event.set()


_OUTPUT_ARGUMENTS = {
    ModelFeature.AC_OUTPUT: "ac",
    ModelFeature.DC_OUTPUT: "dc",
    ModelFeature.LIGHT_OUTPUT: "light",
}
_SETTINGS_ARGUMENTS = {
    ModelFeature.ECO_MODE: "eco_enabled",
    ModelFeature.WORK_MODE: "work_mode",
    ModelFeature.ECO_TIMEOUT: "eco_timeout_hours",
    ModelFeature.CAR_CHARGER: "car_charger_enabled",
}


async def _submit_command(
    owner: AllpowersDeviceClient,
    feature: ModelFeature,
    value: bool | WorkMode | int,
    listener: _Listener,
) -> float | None:
    """Route one feature to the same guarded command builder as standard APIs."""
    output_argument = _OUTPUT_ARGUMENTS.get(feature)
    if output_argument is not None:
        return await commands._async_set_output(
            owner, feature, listener=listener, **{output_argument: cast(Any, value)}
        )
    if feature is ModelFeature.CAR_CHARGER:
        commands._require_car_charger_opt_in(owner)
    settings_argument = _SETTINGS_ARGUMENTS.get(feature)
    if settings_argument is None:
        raise ValueError(f"Unsupported confirmed control: {feature.value}")
    return await commands._async_update_settings(
        owner, feature, listener=listener, **{settings_argument: cast(Any, value)}
    )


async def async_execute_confirmed(
    owner: AllpowersDeviceClient, feature: ModelFeature, value: bool | WorkMode | int
) -> ConfirmedOutcome:
    """Submit one authorized command and wait outside the operation lock."""
    listener = _Listener()
    try:
        deadline = await _submit_command(owner, feature, value, listener)
    except WriteNotAttemptedError:
        raise
    except Exception as ex:
        if listener.end is None:
            raise
        reason = (
            "disconnected"
            if listener.end is TransactionEnd.SESSION_ENDED
            else "send_failed"
        )
        raise CommandUnconfirmedError(reason) from ex

    if deadline is None:
        return ConfirmedOutcome.ALREADY_SATISFIED
    while listener.end is None:
        remaining = deadline - owner._loop_time()
        if remaining > 0:
            try:
                await asyncio.wait_for(listener.event.wait(), remaining + 0.001)
            except TimeoutError:
                pass
        now = owner._loop_time()
        if listener.end is None and now > deadline:
            transactions._expire_confirmation_deadlines(owner, now)
            listener.finished(TransactionEnd.TIMED_OUT)
        elif listener.end is None:
            await asyncio.sleep(0)
    if listener.end is TransactionEnd.CONFIRMED:
        return ConfirmedOutcome.CONFIRMED
    reason = (
        "contradictory"
        if listener.end is TransactionEnd.TIMED_OUT and listener.contradicted
        else "timeout"
        if listener.end is TransactionEnd.TIMED_OUT
        else "disconnected"
        if listener.end is TransactionEnd.SESSION_ENDED
        else "send_failed"
    )
    raise CommandUnconfirmedError(reason)
