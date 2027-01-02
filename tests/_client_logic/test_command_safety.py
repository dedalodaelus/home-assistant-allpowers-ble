"""Client command and write safety contracts."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from time import monotonic

import pytest

from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.device_client.model_support import (
    ModelFeatureCapability,
    PhysicalPresence,
)
from custom_components.allpowers_ble.protocol import WorkMode
from tests.ha_stubs import FakeBleakError
from tests._client_logic.support import (
    AllpowersBLEClient,
    NotConnectedError,
    _fake_home_assistant,
    _connected_client,
    _pending_output_transaction,
    _pending_settings_transaction,
    _settings,
    _status,
    client_module,
    fake_notification_characteristic,
)


def test_snapshot_guards_reject_disconnected_state() -> None:
    client, _ = _connected_client()
    client._connected = False

    with pytest.raises(client_module.StateUnavailableError, match="fresh status"):
        client._safe_output_snapshot()
    with pytest.raises(client_module.StateUnavailableError, match="fresh settings"):
        client._safe_settings_snapshot()

    client._connected = True
    client._settings_monotonic = None
    with pytest.raises(client_module.StateUnavailableError, match="fresh settings"):
        client._safe_settings_snapshot()


def test_settings_revision_is_not_fresh_outside_current_gatt_session() -> None:
    client, _ = _connected_client()
    assert client._settings_are_fresh()

    client._disconnect_event.set()
    assert not client._settings_are_fresh()
    client._disconnect_event.clear()

    client._connected = False
    assert not client._settings_are_fresh()
    client._connected = True

    client._settings_monotonic = monotonic() - client.options.settings_stale_timeout - 1
    assert not client._settings_are_fresh()


@pytest.mark.asyncio
async def test_output_command_requires_fresh_status() -> None:
    client, _ = _connected_client()
    client._status = _status()
    client._status_monotonic = (
        asyncio.get_running_loop().time() - client.options.stale_timeout - 1
    )

    with pytest.raises(client_module.StateUnavailableError, match="fresh status"):
        await client.async_set_ac(True)


@pytest.mark.asyncio
async def test_output_command_rejects_unknown_status_bits_on_verified_profile() -> None:
    client, _ = _connected_client()
    client._settings = _settings(hardware_version="0.3", raw_hardware_version=0x03)
    client._settings_monotonic = asyncio.get_running_loop().time()
    client._status = _status(raw_flags=0x14)
    client._status_monotonic = asyncio.get_running_loop().time()

    with pytest.raises(client_module.StateUnavailableError, match="unknown flag bits"):
        await client.async_set_ac(True)


@pytest.mark.asyncio
async def test_sequential_settings_commands_preserve_unknown_bits(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, fake = _connected_client()
    client._settings = _settings()
    client._settings_monotonic = asyncio.get_running_loop().time()

    await client.async_set_eco(True)
    matching = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(
        fake_notification_characteristic(), bytearray(matching)
    )
    await client.async_set_work_mode(WorkMode.FAST)

    assert fake.writes[0][7] == 0xA1
    assert fake.writes[1][7] == 0xA5
    assert fake.writes[1][8] == 2


@pytest.mark.asyncio
async def test_consecutive_settings_commands_handle_contradictory_and_duplicate_confirmations(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, _ = _connected_client()
    client._settings = _settings()
    client._settings_monotonic = asyncio.get_running_loop().time()

    await client.async_set_eco(True)
    with pytest.raises(client_module.StateUnavailableError, match="confirmation"):
        await client.async_set_work_mode(WorkMode.FAST)
    eco_only = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(
        fake_notification_characteristic(), bytearray(eco_only)
    )
    await client.async_set_work_mode(WorkMode.FAST)

    pending = client._pending_settings_transaction
    assert pending is not None
    assert pending.target.eco_enabled is True
    assert pending.target.work_mode is WorkMode.FAST

    contradictory = notification_builder(
        0x03,
        bytes((0xA1, 2, 0x00, 0x00, 0x03, 0x11)),
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(contradictory)
    )
    assert client._pending_settings_transaction is not None

    matching = notification_builder(
        0x03,
        bytes((0xA5, 2, 0x00, 0x00, 0x03, 0x11)),
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(matching)
    )
    assert _pending_settings_transaction(client) is None

    client._notification_handler(
        fake_notification_characteristic(), bytearray(matching)
    )
    assert _pending_settings_transaction(client) is None


@pytest.mark.asyncio
async def test_multiple_clients_keep_transactions_isolated(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    first, _ = _connected_client()
    second, _ = _connected_client()
    first._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    second._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    now = asyncio.get_running_loop().time()
    first._status_monotonic = now
    second._status_monotonic = now

    await first.async_set_ac(True)
    await second.async_set_dc(True)

    assert first._pending_output_transaction is not None
    assert _pending_output_transaction(second) is not None

    ac_only = notification_builder(
        0x01,
        bytes((0x02, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )
    dc_only = notification_builder(
        0x01,
        bytes((0x01, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )

    first._notification_handler(fake_notification_characteristic(), bytearray(ac_only))
    assert _pending_output_transaction(first) is None
    assert _pending_output_transaction(second) is not None

    second._notification_handler(fake_notification_characteristic(), bytearray(dc_only))
    assert second._pending_output_transaction is None


@pytest.mark.asyncio
async def test_settings_command_requires_fresh_settings() -> None:
    client, fake = _connected_client()
    client._settings_monotonic = None

    with pytest.raises(client_module.StateUnavailableError):
        await client.async_set_eco(True)
    assert not fake.writes


@pytest.mark.asyncio
async def test_settings_command_rejects_reserved_work_mode_on_verified_profile() -> (
    None
):
    client, _ = _connected_client()
    client._settings = _settings(
        hardware_version="0.3",
        raw_hardware_version=0x03,
        work_mode=None,
    )
    client._settings_monotonic = asyncio.get_running_loop().time()

    with pytest.raises(client_module.StateUnavailableError, match="reserved work mode"):
        await client.async_set_eco(True)


@pytest.mark.asyncio
async def test_settings_command_rejects_unsupported_timeout_on_verified_profile() -> (
    None
):
    client, _ = _connected_client()
    client._settings = _settings(
        hardware_version="0.3",
        raw_hardware_version=0x03,
        eco_timeout_hours=9,
    )
    client._settings_monotonic = asyncio.get_running_loop().time()

    with pytest.raises(
        client_module.StateUnavailableError, match="unsupported ECO timeout"
    ):
        await client.async_set_eco(True)


@pytest.mark.asyncio
async def test_car_charger_must_be_explicitly_enabled() -> None:
    client, _ = _connected_client()
    client._settings = _settings()
    client._settings_monotonic = asyncio.get_running_loop().time()

    with pytest.raises(client_module.StateUnavailableError, match="disabled"):
        await client.async_set_car_charger(True)


@pytest.mark.asyncio
async def test_car_charger_enabled_option() -> None:
    options = ConnectionOptions(enable_car_charger=True)
    client, fake = _connected_client(options)
    client._settings = _settings()
    client._settings_monotonic = asyncio.get_running_loop().time()

    await client.async_set_car_charger(True)

    assert fake.writes[-1][7] == 0xB0


@pytest.mark.asyncio
async def test_queued_car_charger_rechecks_live_option_under_operation_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(enable_car_charger=True)
    client, fake = _connected_client(options)
    client._settings = _settings()
    client._settings_monotonic = asyncio.get_running_loop().time()
    before = client._settings
    queued = asyncio.Event()
    send = client.async_set_car_charger

    async def signal_queued(enabled: bool) -> None:
        queued.set()
        await send(enabled)

    monkeypatch.setattr(client, "async_set_car_charger", signal_queued)
    await client._operation_lock.acquire()
    command = asyncio.create_task(client.async_set_car_charger(True))
    prepared = False
    try:
        await asyncio.wait_for(queued.wait(), timeout=1)
        await client.async_apply_options(ConnectionOptions(enable_car_charger=False))
        prepared = True
    finally:
        if not prepared and not command.done():
            command.cancel()
            await asyncio.gather(command, return_exceptions=True)
        client._operation_lock.release()

    with pytest.raises(client_module.StateUnavailableError, match="disabled"):
        await asyncio.wait_for(command, timeout=1)

    assert fake.writes == []
    assert client._settings is before
    assert client._pending_settings_transaction is None


@pytest.mark.asyncio
async def test_car_charger_disabled_request_is_rejected_before_waiting_for_lock() -> (
    None
):
    client, fake = _connected_client()
    client._settings = _settings()
    client._settings_monotonic = asyncio.get_running_loop().time()
    before = client._settings
    await client._operation_lock.acquire()
    command = asyncio.create_task(client.async_set_car_charger(True))
    admission_error: BaseException | None = None
    try:
        try:
            await asyncio.wait_for(asyncio.shield(command), timeout=1)
        except client_module.StateUnavailableError as ex:
            admission_error = ex
        except TimeoutError:
            pass
        await client.async_apply_options(ConnectionOptions(enable_car_charger=True))
    finally:
        client._operation_lock.release()

    if not command.done():
        await asyncio.wait_for(command, timeout=1)

    assert isinstance(admission_error, client_module.StateUnavailableError)
    assert admission_error.reason == "unsupported_capability"
    assert fake.writes == []
    assert client._settings is before
    assert client._pending_settings_transaction is None


@pytest.mark.asyncio
async def test_write_commands_are_rejected_for_read_only_profiles() -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings = _settings(hardware_version="1.0", raw_hardware_version=0x10)
    client._settings_monotonic = now

    try:
        with pytest.raises(
            client_module.StateUnavailableError,
            match="Unsupported output command for active model profile",
        ):
            await client.async_set_ac(True)
        with pytest.raises(
            client_module.StateUnavailableError,
            match="Unsupported settings command for active model profile",
        ):
            await client.async_set_eco(True)
        with pytest.raises(
            client_module.StateUnavailableError,
            match="Unsupported settings keepalive command for active model profile",
        ):
            await client.async_send_settings_keepalive()
    finally:
        assert fake.writes == [], "read-only profile attempted a GATT write"

    assert fake.writes == []


@pytest.mark.asyncio
async def test_runtime_profile_downgrade_blocks_subsequent_writes() -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings = _settings(hardware_version="0.3", raw_hardware_version=0x03)
    client._settings_monotonic = now

    await client.async_set_ac(True)
    assert len(fake.writes) == 1

    client._status = _status(ac_enabled=True)
    client._status_monotonic = asyncio.get_running_loop().time()
    client._settings = _settings(hardware_version="1.0", raw_hardware_version=0x10)
    client._settings_monotonic = asyncio.get_running_loop().time()
    client._pending_output_transaction = None
    client._pending_settings_transaction = None

    with pytest.raises(client_module.StateUnavailableError, match="Unsupported output"):
        await client.async_set_dc(True)
    with pytest.raises(
        client_module.StateUnavailableError,
        match="Unsupported settings command",
    ):
        await client.async_set_eco(False)

    assert len(fake.writes) == 1


@pytest.mark.asyncio
async def test_settings_keepalive_reuses_raw_snapshot() -> None:
    client, fake = _connected_client()
    assert not client.options.settings_keepalive
    client._settings = _settings(raw_flags=0xE4, eco_timeout_hours=6)
    client._settings_monotonic = asyncio.get_running_loop().time()

    await client.async_send_settings_keepalive()

    assert fake.writes[-1][7:9] == bytes((0xE4, 6))


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings", "keepalive"])
async def test_authorized_runtime_profile_without_semantic_contract_blocks_gatt_tx(
    group: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.allpowers_ble.device_client import model_support
    from custom_components.allpowers_ble.protocol import semantics

    profile = "controlled-profile-without-contract"
    monkeypatch.setitem(model_support._VERIFIED_R600_REVISIONS, ("0.3", 0x03), profile)
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._session_hardware_revision = ("0.3", 0x03)
    client._status = _status()
    client._status_monotonic = now
    client._settings = _settings()
    client._settings_monotonic = now
    if group != "keepalive":
        client._model_feature_capability = lambda _support, feature: (
            ModelFeatureCapability(
                feature=feature,
                physical_presence=PhysicalPresence.PRESENT,
                production_authorized=True,
            )
        )
    monkeypatch.setattr(semantics, "_OUTPUT_WRITE_CONTRACTS", {})
    monkeypatch.setattr(semantics, "_SETTINGS_WRITE_CONTRACTS", {})

    command = {
        "output": lambda: client.async_set_ac(True),
        "settings": lambda: client.async_set_eco(True),
        "keepalive": client.async_send_settings_keepalive,
    }[group]
    with pytest.raises(
        client_module.StateUnavailableError,
        match=f"no semantic contract is defined for active model profile {profile}",
    ) as error:
        await command()
    assert error.value.reason == "semantic_validation"

    assert fake.writes == []
    assert _pending_output_transaction(client) is None
    assert _pending_settings_transaction(client) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings", "keepalive"])
async def test_registered_runtime_contract_allows_its_write_group(
    group: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.allpowers_ble.device_client import model_support
    from custom_components.allpowers_ble.protocol import semantics

    profile = "controlled-profile-with-contract"
    monkeypatch.setitem(model_support._VERIFIED_R600_REVISIONS, ("0.3", 0x03), profile)
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._session_hardware_revision = ("0.3", 0x03)
    client._status = _status()
    client._status_monotonic = now
    client._settings = _settings()
    client._settings_monotonic = now
    if group != "keepalive":
        client._model_feature_capability = lambda _support, feature: (
            ModelFeatureCapability(
                feature=feature,
                physical_presence=PhysicalPresence.PRESENT,
                production_authorized=True,
            )
        )
    monkeypatch.setattr(
        semantics,
        "_OUTPUT_WRITE_CONTRACTS",
        {profile: lambda _status: ()} if group == "output" else {},
    )
    monkeypatch.setattr(
        semantics,
        "_SETTINGS_WRITE_CONTRACTS",
        {profile: lambda _settings: ()} if group != "output" else {},
    )

    command = {
        "output": lambda: client.async_set_ac(True),
        "settings": lambda: client.async_set_eco(True),
        "keepalive": client.async_send_settings_keepalive,
    }[group]
    await command()

    assert fake.writes == [
        {
            "output": bytes.fromhex("A5 65 00 B1 01 01 00 22 53"),
            "settings": bytes.fromhex("A5 65 00 B1 01 02 02 A1 02 D3"),
            "keepalive": bytes.fromhex("A5 65 00 B1 01 02 02 A0 02 D2"),
        }[group]
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("registered_group", "blocked_group"),
    [("output", "settings"), ("settings", "output")],
)
async def test_contract_for_one_group_does_not_authorize_another(
    registered_group: str,
    blocked_group: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.allpowers_ble.device_client import model_support
    from custom_components.allpowers_ble.protocol import semantics

    profile = "controlled-profile-with-one-contract"
    monkeypatch.setitem(model_support._VERIFIED_R600_REVISIONS, ("0.3", 0x03), profile)
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._session_hardware_revision = ("0.3", 0x03)
    client._status = _status()
    client._status_monotonic = now
    client._settings = _settings()
    client._settings_monotonic = now
    client._model_feature_capability = lambda _support, feature: ModelFeatureCapability(
        feature=feature,
        physical_presence=PhysicalPresence.PRESENT,
        production_authorized=True,
    )
    monkeypatch.setattr(
        semantics,
        "_OUTPUT_WRITE_CONTRACTS",
        {profile: lambda _status: ()} if registered_group == "output" else {},
    )
    monkeypatch.setattr(
        semantics,
        "_SETTINGS_WRITE_CONTRACTS",
        {profile: lambda _settings: ()} if registered_group == "settings" else {},
    )

    allowed = (
        client.async_set_ac(True)
        if registered_group == "output"
        else client.async_set_eco(True)
    )
    await allowed
    client._pending_output_transaction = None
    client._pending_settings_transaction = None
    client._status = _status(ac_enabled=True)
    client._status_monotonic = asyncio.get_running_loop().time()
    client._settings = _settings(eco_enabled=True)
    client._settings_monotonic = asyncio.get_running_loop().time()
    blocked = (
        client.async_set_eco(False)
        if blocked_group == "settings"
        else client.async_set_ac(False)
    )
    with pytest.raises(
        client_module.StateUnavailableError,
        match="no semantic contract is defined",
    ):
        await blocked
    assert len(fake.writes) == 1


@pytest.mark.asyncio
async def test_output_write_does_not_update_settings_keepalive_activity() -> None:
    options = ConnectionOptions(settings_keepalive=True)
    client, _ = _connected_client(options)
    client._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    client._status_monotonic = asyncio.get_running_loop().time()
    client._initial_settings_keepalive_pending = True
    client._last_settings_keepalive_monotonic = None

    await client.async_set_ac(True)

    assert client._initial_settings_keepalive_pending is True
    assert client._last_settings_keepalive_monotonic is None


@pytest.mark.asyncio
async def test_settings_write_updates_settings_keepalive_activity() -> None:
    options = ConnectionOptions(settings_keepalive=True)
    client, _ = _connected_client(options)
    client._settings = _settings(eco_enabled=False)
    client._settings_monotonic = asyncio.get_running_loop().time()
    client._initial_settings_keepalive_pending = True
    client._last_settings_keepalive_monotonic = None

    await client.async_set_eco(True)

    assert client._initial_settings_keepalive_pending is False
    assert client._last_settings_keepalive_monotonic is not None


@pytest.mark.asyncio
async def test_status_request_records_write() -> None:
    client, fake = _connected_client()

    await client.async_request_status()

    assert fake.writes == [bytes.fromhex("A5 65 B1 00 01 06 01 00 00 00 00 00")]
    assert client._last_status_request_monotonic is not None


@pytest.mark.asyncio
async def test_write_rejects_disconnected_client() -> None:
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="R600",
        options=ConnectionOptions(),
    )

    with pytest.raises(NotConnectedError):
        await client.async_request_status()


@pytest.mark.asyncio
async def test_write_error_updates_statistics_and_reconnect_event() -> None:
    client, fake = _connected_client()
    fake.raise_on_write = FakeBleakError("radio failed")

    with pytest.raises(FakeBleakError):
        await client.async_request_status()

    assert client.snapshot().statistics.write_errors == 1
    assert client._disconnect_event.is_set()
    assert "radio failed" in (client.snapshot().last_error or "")


@pytest.mark.asyncio
async def test_command_builders_require_active_session_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _connected_client()
    client._status = _status()
    client._settings = _settings()
    client._status_monotonic = asyncio.get_running_loop().time()
    client._settings_monotonic = asyncio.get_running_loop().time()
    client._active_session_generation = None

    async def no_write(_frame: bytes) -> None:
        return None

    monkeypatch.setattr(client, "_write_frame_unlocked", no_write)

    with pytest.raises(NotConnectedError, match="not connected"):
        await client.async_set_ac(True)
    with pytest.raises(NotConnectedError, match="not connected"):
        await client.async_set_eco(True)
    with pytest.raises(NotConnectedError, match="not connected"):
        await client.async_send_settings_keepalive()


def test_ambiguous_blocked_state_rejects_writes_until_next_version() -> None:
    client, _ = _connected_client()
    now = monotonic()
    client._status = _status()
    client._status_monotonic = now
    client._status_version = 1
    client._output_blocked_until_version = 2

    with pytest.raises(client_module.StateUnavailableError, match="ambiguous"):
        client._safe_output_snapshot()

    client._settings = _settings()
    client._settings_monotonic = now
    client._settings_version = 1
    client._settings_blocked_until_version = 2

    with pytest.raises(client_module.StateUnavailableError, match="ambiguous"):
        client._safe_settings_snapshot()
