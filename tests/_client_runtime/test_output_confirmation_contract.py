"""Output confirmation stays bound to the contract that issued the command."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Literal

import pytest

from custom_components.allpowers_ble.client import (
    AllpowersBLEClient,
    CandidatePolicy,
    ConnectedRoute,
    ModelFeature,
    NOTIFY_UUID,
    PhysicalPresence,
    SERVICE_UUID,
    WRITE_UUID,
)
from custom_components.allpowers_ble.device_client.decisions.transactions import (
    PendingOutputTransaction,
)
from custom_components.allpowers_ble.device_client.commands import (
    _hil_status_matches_target,
)
from custom_components.allpowers_ble.hil.trace import Capture
from custom_components.allpowers_ble.protocol import (
    StateUnavailableError,
    StatusData,
    encode_status_request,
    has_output_write_contract,
)
from tests._client_runtime.support import (
    _pending_output_transaction_is_clear,
    connect_client_with_fake_transport,
    make_client,
)
from tests.conftest import build_notification
from tests.ha_stubs import FakeCharacteristic, FakeClient
from tests.hil.support.capture_fixtures import _attach_capture, new_capture

ContractLoss = Literal["none", "identity", "hardware"]
Phase = Literal["during", "after"]

# Status bits: DC=0x01, AC=0x02, light=0x10. 0x80 has no known meaning.
AC_ON = 0x02
AC_ON_WITH_UNKNOWN_BIT = 0x82


class SilentR600(FakeClient):
    """Answer the setup poll, but never echo a control command by itself."""

    def __init__(self) -> None:
        super().__init__()
        self.commands: list[int] = []
        self.during_command: Callable[[], Awaitable[None]] | None = None

    def _push(self, frame: bytes) -> None:
        assert self.notification_callback is not None
        self.notification_callback(FakeCharacteristic(), bytearray(frame))

    def push_status(self, flags: int) -> None:
        self._push(build_notification(0x01, bytes((flags, 73, 1, 44, 0, 150, 0, 120))))

    def push_revision(self, raw_hardware: int) -> None:
        self._push(build_notification(0x03, bytes((0xA0, 2, 0, 0, raw_hardware, 0x34))))

    async def write_gatt_char(
        self, characteristic: object, data: bytes, *, response: bool
    ) -> None:
        await super().write_gatt_char(characteristic, data, response=response)
        if bytes(data) == encode_status_request():
            self.push_revision(0x03)
            self.push_status(0x00)
            return
        assert bytes(data[:7]) == bytes.fromhex("a56500b1010100")
        self.commands.append(data[7])
        if self.during_command is not None:
            await self.during_command()


async def _connected_r600(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[AllpowersBLEClient, SilentR600, Capture, list[float]]:
    client = make_client()
    station = SilentR600()
    clock = [1.0]
    await connect_client_with_fake_transport(client, station, monkeypatch, clock)
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    capture = new_capture()
    _attach_capture(client, capture)
    return client, station, capture, clock


def _lose_contract(
    client: AllpowersBLEClient, station: SilentR600, loss: ContractLoss
) -> None:
    if loss == "identity":
        client.update_advertisement(SimpleNamespace(name="AP S700 V2.0", rssi=-60))
    elif loss == "hardware":
        station.push_revision(0x04)


def _restore_contract(
    client: AllpowersBLEClient, station: SilentR600, loss: ContractLoss
) -> None:
    if loss == "identity":
        client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-60))
    elif loss == "hardware":
        station.push_revision(0x03)


async def _submit_ac(
    client: AllpowersBLEClient,
    station: SilentR600,
    phase: Phase,
    inject: Callable[[], None],
) -> None:
    """Send AC on and deliver telemetry before or after the GATT write returns."""

    async def inject_during_command() -> None:
        inject()

    if phase == "during":
        station.during_command = inject_during_command
    await client.async_set_ac(True)
    station.during_command = None
    if phase == "after":
        inject()


async def _assert_dc_rejected(client: AllpowersBLEClient, match: str) -> None:
    with pytest.raises(StateUnavailableError, match=match):
        await client.async_set_dc(True)


def _convergence(capture: Capture) -> list[str]:
    return [
        row["event"]
        for row in capture.events
        if row["event"]
        in {"telemetry_match_pending_submission", "transaction_confirmed"}
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["during", "after"])
@pytest.mark.parametrize("loss", ["none", "identity", "hardware"])
async def test_unrepresentable_status_never_confirms_or_unblocks_dc(
    monkeypatch: pytest.MonkeyPatch, loss: ContractLoss, phase: Phase
) -> None:
    """Replay the confirmation and revision pairs recorded for issue 670."""
    client, station, capture, _ = await _connected_r600(monkeypatch)

    def inject() -> None:
        station.push_status(AC_ON_WITH_UNKNOWN_BIT)
        _lose_contract(client, station, loss)
        station.push_status(AC_ON_WITH_UNKNOWN_BIT)

    await _submit_ac(client, station, phase, inject)

    assert _convergence(capture) == []
    assert not _pending_output_transaction_is_clear(client)
    await _assert_dc_rejected(
        client, "pending" if loss == "none" else "Unsupported output command"
    )

    _restore_contract(client, station, loss)
    station.push_status(0x00)
    await _assert_dc_rejected(client, "confirmation is pending")
    assert station.commands == [0x02]

    station.push_status(AC_ON)
    assert _convergence(capture) == ["transaction_confirmed"]
    await client.async_set_dc(True)
    assert station.commands == [0x02, 0x03]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["during", "after"])
@pytest.mark.parametrize("loss", ["identity", "hardware"])
async def test_matching_status_needs_the_issuing_contract(
    monkeypatch: pytest.MonkeyPatch, loss: ContractLoss, phase: Phase
) -> None:
    """A representable match is not evidence while the contract is missing."""
    client, station, capture, _ = await _connected_r600(monkeypatch)

    def inject() -> None:
        _lose_contract(client, station, loss)
        station.push_status(AC_ON)

    await _submit_ac(client, station, phase, inject)

    assert _convergence(capture) == []
    assert not _pending_output_transaction_is_clear(client)
    _restore_contract(client, station, loss)
    await _assert_dc_rejected(client, "confirmation is pending")
    assert station.commands == [0x02]

    station.push_status(AC_ON)
    assert _convergence(capture) == ["transaction_confirmed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("loss", ["none", "identity", "hardware"])
async def test_provisional_match_is_not_final_after_losing_the_contract(
    monkeypatch: pytest.MonkeyPatch, loss: ContractLoss
) -> None:
    """The contract must still apply when the GATT write returns."""
    client, station, capture, _ = await _connected_r600(monkeypatch)

    def inject() -> None:
        station.push_status(AC_ON)
        _lose_contract(client, station, loss)

    await _submit_ac(client, station, "during", inject)

    provisional = ["telemetry_match_pending_submission"]
    confirmed = [*provisional, "transaction_confirmed"]
    kept = loss == "none"
    assert _convergence(capture) == (confirmed if kept else provisional)
    assert _pending_output_transaction_is_clear(client) is kept

    _restore_contract(client, station, loss)
    station.push_status(AC_ON)
    assert _convergence(capture) == confirmed
    assert _pending_output_transaction_is_clear(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("sibling_flags", [0x03, 0x12])
async def test_sibling_mismatch_keeps_dependent_output_blocked(
    monkeypatch: pytest.MonkeyPatch, sibling_flags: int
) -> None:
    client, station, capture, _ = await _connected_r600(monkeypatch)

    await client.async_set_ac(True)
    station.push_status(sibling_flags)

    assert _convergence(capture) == []
    await _assert_dc_rejected(client, "confirmation is pending")
    station.push_status(AC_ON)
    assert _convergence(capture) == ["transaction_confirmed"]
    assert station.commands == [0x02]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("loss", "flags"),
    [
        ("none", 0x82),
        ("identity", 0x82),
        ("identity", 0x00),
        ("hardware", 0x82),
        ("hardware", 0x00),
    ],
)
async def test_expired_group_stays_blocked_until_a_contract_valid_status(
    monkeypatch: pytest.MonkeyPatch, loss: ContractLoss, flags: int
) -> None:
    client, station, capture, clock = await _connected_r600(monkeypatch)

    await client.async_set_ac(True)
    _lose_contract(client, station, loss)
    clock[0] += 30 + 1
    station.push_status(flags)
    assert any(row["event"] == "transaction_timed_out" for row in capture.events)
    station.push_status(flags)
    _restore_contract(client, station, loss)

    await _assert_dc_rejected(client, "ambiguous")
    assert station.commands == [0x02]
    assert _convergence(capture) == []

    station.push_status(0x00)
    await client.async_set_dc(True)
    assert station.commands == [0x02, 0x01]


@pytest.mark.asyncio
@pytest.mark.parametrize("loss", ["identity", "hardware"])
async def test_cancelled_command_stays_blocked_until_a_contract_valid_status(
    monkeypatch: pytest.MonkeyPatch, loss: ContractLoss
) -> None:
    client, station, capture, _ = await _connected_r600(monkeypatch)
    entered = asyncio.Event()

    async def hang() -> None:
        _lose_contract(client, station, loss)
        station.push_status(AC_ON)
        entered.set()
        await asyncio.Event().wait()

    station.during_command = hang
    task = asyncio.create_task(client.async_set_ac(True))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    station.during_command = None

    station.push_status(AC_ON)
    _restore_contract(client, station, loss)
    await _assert_dc_rejected(client, "ambiguous")
    assert station.commands == [0x02]
    assert _convergence(capture) == []

    station.push_status(AC_ON)
    await client.async_set_dc(True)
    assert station.commands == [0x02, 0x03]


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_candidate_transaction_needs_its_own_validator(
    monkeypatch: pytest.MonkeyPatch, accepted: bool
) -> None:
    """A HIL candidate converges only when its reviewed validator agrees."""
    client, station, _, clock = await _connected_r600(monkeypatch)
    generation = client._active_session_generation
    assert generation is not None

    def validator(profile: str, current: StatusData) -> bool:
        return accepted and profile == "r600-hw-0.3" and current.ac_enabled

    client._pending_output_transaction = PendingOutputTransaction(
        session_generation=generation,
        source_version=client._status_version,
        target_dc=False,
        target_ac=True,
        target_light=False,
        sent_monotonic=clock[0],
        confirm_deadline_monotonic=clock[0] + 10,
        issuing_profile="r600-hw-0.3",
        candidate_validator=validator,
    )
    station.push_status(AC_ON)

    assert _pending_output_transaction_is_clear(client) is accepted


@pytest.mark.asyncio
async def test_matching_status_needs_the_issuing_profile_when_both_have_contracts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A different registered profile cannot confirm an R600 transaction."""
    client, station, capture, _ = await _connected_r600(monkeypatch)
    issuing_support = client._runtime_model_support
    alternate_profile = "ap-r1500-lite-hw-0.1-evidence"
    assert has_output_write_contract(alternate_profile)

    await client.async_set_ac(True)
    monkeypatch.setattr(
        client,
        "_runtime_model_support",
        lambda: SimpleNamespace(profile=alternate_profile),
    )
    station.push_status(AC_ON)

    assert _convergence(capture) == []
    assert not _pending_output_transaction_is_clear(client)

    monkeypatch.setattr(client, "_runtime_model_support", issuing_support)
    station.push_status(AC_ON)
    assert _convergence(capture) == ["transaction_confirmed"]
    assert _pending_output_transaction_is_clear(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["invalid", "late", "expired"])
async def test_hil_result_waits_for_status_accepted_by_both_contracts(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Rejected telemetry cannot make HIL report a pending write as confirmed."""
    client, station, _, clock = await _connected_r600(monkeypatch)
    generation = client._active_session_generation
    assert generation is not None
    support = client._runtime_model_support()
    feature = ModelFeature.AC_OUTPUT
    session_revision = client._session_hardware_revision
    assert session_revision is not None
    hardware = session_revision[0]
    assert isinstance(hardware, str)
    client_settings = client._settings
    assert client_settings is not None
    firmware = client_settings.firmware_version

    def validator(profile: str, current: StatusData) -> bool:
        return profile == support.profile

    policy = CandidatePolicy(
        support.model,
        hardware,
        firmware,
        support.profile,
        feature,
        (SERVICE_UUID, WRITE_UUID, NOTIFY_UUID),
        PhysicalPresence.PRESENT,
        validator,
    )
    client._connected_route = (
        generation,
        ConnectedRoute("local_adapter", "bluez", "bluez_device_path"),
    )
    monkeypatch.setattr(
        client,
        "_model_feature_capability",
        lambda *_args: SimpleNamespace(
            hil_candidate_eligible=True, physical_presence=PhysicalPresence.PRESENT
        ),
    )
    monkeypatch.setattr(
        client,
        "_hil_candidate_policy_provider",
        lambda: {(support.model, hardware, firmware, feature): policy},
    )
    client._options = client.options.__class__(
        **{
            **{
                field: getattr(client.options, field)
                for field in client.options.__dataclass_fields__
            },
        }
    )
    monkeypatch.setattr(
        "custom_components.allpowers_ble.device_client.transactions.OUTPUT_CONFIRMATION_TIMEOUT",
        0.02,
    )

    def schedule_status_refresh() -> None:
        if case in {"late", "expired"}:
            clock[0] += 0.03
        if case == "late":
            station.push_status(AC_ON)

    monkeypatch.setattr(client, "_schedule_status_refresh", schedule_status_refresh)

    async def inject_rejected_status() -> None:
        if case == "invalid":
            station.push_status(AC_ON_WITH_UNKNOWN_BIT)

    station.during_command = inject_rejected_status
    match = (
        "confirmation arrived after deadline"
        if case == "late"
        else "confirmation timed out"
    )
    with pytest.raises(TimeoutError, match=match):
        await client.async_hil_set_output(
            feature,
            True,
            expected_generation=generation,
            semantic_validator=validator,
            expected_model=support.model,
            expected_hardware=hardware,
            expected_firmware=firmware,
        )

    assert _pending_output_transaction_is_clear(client) is (case == "late")
    assert station.commands == [0x02]


def test_hil_confirmation_requires_preserved_s700_flags_to_match_target() -> None:
    """A changed S700 frequency flag cannot confirm the submitted output."""
    transaction = PendingOutputTransaction(
        session_generation=1,
        source_version=1,
        target_dc=False,
        target_ac=True,
        target_light=False,
        target_preserved_flags=0x10,
        sent_monotonic=1.0,
        confirm_deadline_monotonic=2.0,
        issuing_profile="ap-s700-v2.0-evidence",
        candidate_validator=lambda *_: True,
    )
    observed = StatusData(
        dc_enabled=False,
        ac_enabled=True,
        light_enabled=False,
        battery_percent=50,
        input_power_w=0,
        output_power_w=10,
        remaining_minutes=30,
        raw_flags=0x0E,
    )

    assert not _hil_status_matches_target(
        "ap-s700-v2.0-evidence", observed, transaction
    )
