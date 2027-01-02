"""AP S700 V2.0 AC/DC writes preserve passive status and output flags."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Literal

import pytest

from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.device_client.commands import (
    _preserved_flags_for_status,
)
from custom_components.allpowers_ble.device_client.models import ConnectedRoute
from custom_components.allpowers_ble.protocol import StateUnavailableError
from tests._client_runtime.support import (
    connect_client_with_fake_transport,
    make_client,
)
from tests._support.s700_station import S700Station, status_frame
from tests.ha_stubs import FakeCharacteristic
from tests.helpers import status

SCOPE = "ap-s700-v2.0/hw-unreported/fw-unreported/v1"


async def _connected_s700(
    monkeypatch: pytest.MonkeyPatch,
    *,
    flags: int = 0x08,
    ac_scope: str | None = SCOPE,
    dc_scope: str | None = SCOPE,
    apply_outputs: bool = True,
) -> tuple[Any, S700Station, list[float]]:
    client = make_client(
        name="AP S700 V2.0",
        options=ConnectionOptions(
            experimental_ac_output_scope=ac_scope,
            experimental_dc_output_scope=dc_scope,
        ),
    )
    station = S700Station(flags=flags, apply_outputs=apply_outputs)
    clock = [1.0]
    await connect_client_with_fake_transport(client, station, monkeypatch, clock)
    return client, station, clock


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_flags", "feature", "target", "frame"),
    [
        (0x08, "ac", True, "a56500b10101001263"),
        (0x0C, "ac", True, "a56500b10101001a6b"),
        (0x09, "ac", True, "a56500b10101001362"),
        (0x18, "ac", True, "a56500b10101003243"),
        (0x0A, "dc", True, "a56500b10101001362"),
        (0x09, "dc", False, "a56500b10101001061"),
        (0x0B, "ac", False, "a56500b10101001160"),
    ],
)
async def test_s700_output_commands_match_independent_literal_frames(
    monkeypatch: pytest.MonkeyPatch,
    status_flags: int,
    feature: str,
    target: bool,
    frame: str,
) -> None:
    client, station, _ = await _connected_s700(monkeypatch, flags=status_flags)

    if feature == "ac":
        await client.async_set_ac(target)
    else:
        await client.async_set_dc(target)

    assert station.writes == [bytes.fromhex(frame)]
    assert client._pending_output_transaction is None


@pytest.mark.asyncio
async def test_s700_status_loss_inside_write_lock_sends_no_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, station, _ = await _connected_s700(monkeypatch, flags=0x08)

    def lose_status() -> tuple[bool, bool, bool]:
        client._status = None
        return False, False, False

    monkeypatch.setattr(client, "_safe_output_snapshot", lose_status)
    with pytest.raises(StateUnavailableError, match="Fresh status"):
        await client.async_set_ac(True)
    assert station.writes == []


def test_preserved_flags_helper_rejects_missing_status() -> None:
    with pytest.raises(StateUnavailableError, match="Fresh status"):
        _preserved_flags_for_status(None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "no-consent",
        "wrong-scope",
        "stale-status",
        "missing-status",
        "identity-conflict",
        "other-s700",
        "unknown-bits",
        "missing-baseline",
        "pending-transaction",
        "disconnected",
    ],
)
async def test_s700_unsafe_output_preconditions_send_no_frame(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    ac_scope = (
        None
        if case == "no-consent"
        else "old-scope"
        if case == "wrong-scope"
        else SCOPE
    )
    client, station, clock = await _connected_s700(
        monkeypatch,
        ac_scope=ac_scope,
        apply_outputs=case != "pending-transaction",
    )
    if case == "stale-status":
        client._status_monotonic = clock[0] - client._options.stale_timeout - 1
    elif case == "missing-status":
        client._status = None
        client._status_monotonic = None
    elif case == "identity-conflict":
        client._identity_conflicted = True
    elif case == "other-s700":
        client._device_identity = "AP S700 V2.1"
    elif case == "unknown-bits":
        assert client._status is not None
        client._status = replace(client._status, raw_flags=0x28)
    elif case == "missing-baseline":
        assert client._status is not None
        client._status = replace(client._status, raw_flags=0x00)
    elif case == "pending-transaction":
        await client.async_set_ac(True)
        assert client.command_readiness("ac_output").reason == ("confirmation_pending")
        assert client.command_readiness("dc_output").reason == ("confirmation_pending")
        with pytest.raises(StateUnavailableError):
            await client.async_set_dc(True)
        assert len(station.writes) == 1
        return
    elif case == "disconnected":
        client._connected = False

    if case in {"stale-status", "missing-status"}:
        assert client.command_readiness("ac_output").reason == "stale_telemetry"
    elif case in {"no-consent", "wrong-scope", "identity-conflict", "other-s700"}:
        assert client.command_readiness("ac_output").reason == (
            "unsupported_capability"
        )

    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(True)
    assert station.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("consented", [False, True])
async def test_s700_experimental_readiness_matches_consent_guard(
    monkeypatch: pytest.MonkeyPatch,
    consented: bool,
) -> None:
    client, station, _ = await _connected_s700(
        monkeypatch, ac_scope=SCOPE if consented else None
    )
    readiness = client.command_readiness("ac_output")
    if consented:
        assert readiness.ready
        await client.async_set_ac(True)
        assert len(station.writes) == 1
    else:
        assert readiness.reason == "unsupported_capability"
        with pytest.raises(StateUnavailableError) as rejected:
            await client.async_set_ac(True)
        assert rejected.value.reason == "unsupported_capability"
        assert station.writes == []


@pytest.mark.asyncio
async def test_s700_output_readiness_uses_status_evidence_not_settings_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, station, clock = await _connected_s700(monkeypatch)
    now = clock[0]
    monkeypatch.setattr(client, "_loop_time", lambda: now)
    client._settings_monotonic = now
    client._status_monotonic = now - client._options.stale_timeout - 1

    assert client.command_readiness("ac_output").reason == "stale_telemetry"
    with pytest.raises(StateUnavailableError) as rejected:
        await client.async_set_ac(True)
    assert rejected.value.reason == "stale_telemetry"
    assert station.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["local_adapter", "active_proxy"])
async def test_s700_controls_do_not_depend_on_transport_route(
    monkeypatch: pytest.MonkeyPatch,
    route: Literal["local_adapter", "active_proxy"],
) -> None:
    client, station, _ = await _connected_s700(monkeypatch, flags=0x0C)
    client._connected_route = (
        1,
        ConnectedRoute(observed_route=route, evidence="no_ha_wrapper"),
    )

    await client.async_set_ac(True)

    assert station.writes == [bytes.fromhex("a56500b10101001a6b")]


@pytest.mark.asyncio
async def test_s700_confirmation_requires_the_same_frequency_and_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, station, _ = await _connected_s700(
        monkeypatch, flags=0x0C, apply_outputs=False
    )
    client._status = status(
        ac_enabled=False, dc_enabled=False, light_enabled=False, raw_flags=0x0C
    )
    client._status_monotonic = client._loop_time()

    await client.async_set_ac(True)
    assert station.writes == [bytes.fromhex("a56500b10101001a6b")]
    assert client._pending_output_transaction is not None
    assert client._pending_output_transaction.target_preserved_flags == 0x18
    assert station.notification_callback is not None
    station.notification_callback(
        FakeCharacteristic(), bytearray(status_frame(flags=0x0A))
    )
    assert client._pending_output_transaction is not None
    station.notification_callback(
        FakeCharacteristic(), bytearray(status_frame(flags=0x0E))
    )
    assert client._pending_output_transaction is None


@pytest.mark.asyncio
async def test_s700_control_does_not_require_settings_notifications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, station, _ = await _connected_s700(monkeypatch, flags=0x08)
    client._settings = None
    client._settings_monotonic = None

    await client.async_set_ac(True)

    assert station.writes == [bytes.fromhex("a56500b10101001263")]


@pytest.mark.asyncio
async def test_s700_confirmation_requires_the_issuing_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An identity conflict cannot confirm or drop the preserved S700 flags."""
    client, station, _ = await _connected_s700(
        monkeypatch, flags=0x0C, apply_outputs=False
    )

    await client.async_set_ac(True)
    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-60))
    station.emit_status(0x0E)
    assert client._pending_output_transaction is not None
    with pytest.raises(StateUnavailableError):
        await client.async_set_dc(True)

    client.update_advertisement(SimpleNamespace(name="AP S700 V2.0", rssi=-60))
    for contradictory_flags in (0x0A, 0x2E):
        station.emit_status(contradictory_flags)
        assert client._pending_output_transaction is not None
    station.emit_status(0x0E)
    assert client._pending_output_transaction is None

    await client.async_set_dc(True)
    assert station.writes == [
        bytes.fromhex("a56500b10101001a6b"),
        bytes.fromhex("a56500b10101001b6a"),
    ]
