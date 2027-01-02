"""Stateful client transaction contracts."""

from __future__ import annotations

from collections.abc import Callable

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from typing import Any

from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import WorkMode
from tests._client_logic.support import (
    NotConnectedError,
    _connected_client,
    _pending_output_transaction,
    _pending_settings_transaction,
    _settings,
    _status,
    client_module,
    fake_notification_characteristic,
)


def test_hil_client_revokes_entry_grants() -> None:
    from custom_components.allpowers_ble.hil.write import KEY, GrantStore

    client, _fake = _connected_client()
    client._config_entry_id = "entry-a"
    grants = GrantStore()
    grants.issue(
        connection_id="connection-a",
        user_id="admin",
        entry_id="entry-a",
        identity="SYNTHETIC",
        hardware="test-hw",
        firmware="1.1",
        generation=1,
        feature="dc_output",
        target=True,
    )
    client.__dict__["_hass"] = SimpleNamespace(data={KEY: grants})
    client._revoke_hil_grants()
    assert grants.grants == {}
    client.__dict__["_hass"] = SimpleNamespace(data={})
    client._revoke_hil_grants()


def test_client_exposes_session_generation_and_pending_transaction_state() -> None:
    client, _ = _connected_client()
    assert client.active_session_generation == 1
    assert client.has_pending_transaction is False
    assert client._settings is not None

    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=0,
        target=client._settings,
        sent_monotonic=0,
        confirm_deadline_monotonic=1,
    )
    assert client.has_pending_transaction is True


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
@pytest.mark.parametrize("write_error", [False, True])
async def test_transaction_deadline_starts_after_write_and_failed_write_blocks_group(
    group: str,
    write_error: bool,
    notification_builder: Callable[[int, bytes], bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, fake = _connected_client()
    now = 100.0
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    monkeypatch.setattr(client, "_loop_time", lambda: now)
    original_write = fake.write_gatt_char
    notification = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x12, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA1, 2, 0, 0, 0x03, 0x11)),
    )

    async def write_and_expire(*args: Any, **kwargs: Any) -> None:
        nonlocal now
        await original_write(*args, **kwargs)
        if group == "output":
            pending: (
                client_module.PendingOutputTransaction
                | client_module.PendingSettingsTransaction
                | None
            ) = _pending_output_transaction(client)
        else:
            pending = _pending_settings_transaction(client)
        assert pending is not None
        now = 500.0
        client._notification_handler(
            fake_notification_characteristic(), bytearray(notification)
        )
        if write_error:
            raise RuntimeError("expired ambiguous write")

    monkeypatch.setattr(fake, "write_gatt_char", write_and_expire)
    command = client.async_set_ac if group == "output" else client.async_set_eco
    if write_error:
        with pytest.raises(RuntimeError, match="expired ambiguous"):
            await command(True)
    else:
        await command(True)
    assert _pending_output_transaction(client) is None
    assert client._pending_settings_transaction is None
    blocked = (
        client._output_blocked_until_version
        if group == "output"
        else client._settings_blocked_until_version
    )
    if write_error:
        assert blocked == 2
        with pytest.raises(client_module.StateUnavailableError, match="ambiguous"):
            await command(True)
    else:
        assert blocked is None
    assert len(fake.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
@pytest.mark.parametrize(
    "guard",
    [
        "pending",
        "ambiguous",
        "stale",
        "semantic",
        "unsupported",
        "disconnected",
        "generation",
    ],
)
async def test_noop_cannot_bypass_snapshot_guards(group: str, guard: str) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    command = client.async_set_ac if group == "output" else client.async_set_eco
    if guard == "pending":
        await command(True)
    elif guard == "ambiguous":
        if group == "output":
            client._output_blocked_until_version = client._status_version + 1
        else:
            client._settings_blocked_until_version = client._settings_version + 1
    elif guard == "stale":
        client._status_monotonic = now - client.options.stale_timeout - 1
        client._settings_monotonic = now - client.options.settings_stale_timeout - 1
    elif guard == "semantic":
        client._status = _status(raw_flags=0x14)
        client._settings = _settings(work_mode=None)
    elif guard == "unsupported":
        client._settings = _settings(hardware_version="1.0", raw_hardware_version=0x10)
    elif guard == "disconnected":
        client._connected = False
    else:
        client._active_session_generation = None
    expected_error = (
        NotConnectedError
        if guard == "generation"
        else client_module.StateUnavailableError
    )
    with pytest.raises(expected_error):
        await command(False)
    assert len(fake.writes) == (1 if guard == "pending" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_transaction_notification_during_write(
    group: str,
    notification_builder: Callable[[int, bytes], bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    original_write = fake.write_gatt_char
    notification = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x12, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA1, 2, 0, 0, 0x03, 0x11)),
    )

    async def write_and_notify(*args: Any, **kwargs: Any) -> None:
        if group == "output":
            pending: (
                client_module.PendingOutputTransaction
                | client_module.PendingSettingsTransaction
                | None
            ) = _pending_output_transaction(client)
        else:
            pending = _pending_settings_transaction(client)
        assert pending is not None
        assert pending.phase is client_module.TransactionPhase.SENDING
        await original_write(*args, **kwargs)
        client._notification_handler(
            fake_notification_characteristic(), bytearray(notification)
        )

    monkeypatch.setattr(fake, "write_gatt_char", write_and_notify)
    if group == "output":
        await client.async_set_ac(True)
        assert client._pending_output_transaction is None
        assert client._status.ac_enabled is True
    else:
        await client.async_set_eco(True)
        assert client._pending_settings_transaction is None
        assert client._settings is not None
        assert client._settings.eco_enabled is True
    assert len(fake.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_transaction_rejects_unconfirmed_dependent_write(group: str) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now

    try:
        if group == "output":
            await client.async_set_ac(True)
            with pytest.raises(
                client_module.StateUnavailableError, match="confirmation"
            ):
                await client.async_set_dc(True)
            assert client._status.ac_enabled is False
        else:
            await client.async_set_eco(True)
            with pytest.raises(
                client_module.StateUnavailableError, match="confirmation"
            ):
                await client.async_set_work_mode(WorkMode.FAST)
            assert client._settings is not None
            assert client._settings.eco_enabled is False
    finally:
        assert len(fake.writes) == 1, "pending transaction caused an extra GATT write"
    assert len(fake.writes) == 1


@pytest.mark.asyncio
async def test_transaction_keepalive_rejects_pending_settings() -> None:
    client, fake = _connected_client()
    client._settings_monotonic = asyncio.get_running_loop().time()
    await client.async_set_eco(True)

    try:
        with pytest.raises(client_module.StateUnavailableError, match="confirmation"):
            await client.async_send_settings_keepalive()
    finally:
        assert len(fake.writes) == 1, (
            "keepalive replayed an unconfirmed settings target"
        )

    assert len(fake.writes) == 1
    assert client._settings is not None
    assert client._settings.eco_enabled is False


@pytest.mark.asyncio
async def test_automatic_keepalive_does_not_replay_pending_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=10,
        stale_timeout=120,
        watchdog_timeout=180,
        settings_stale_timeout=180,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client, fake = _connected_client(options)
    now = 100.0
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    client._connected_monotonic = now
    client._last_packet_monotonic = now
    client._last_status_request_monotonic = now
    monkeypatch.setattr(client, "_loop_time", lambda: now)

    await client.async_set_eco(True)
    assert len(fake.writes) == 1

    now += options.settings_keepalive_interval + 0.1
    reconnects: list[tuple[str, str]] = []

    async def record_reconnect(
        reason: str,
        *,
        category: str = "manual",
        expected_session_generation: int | None = None,
    ) -> None:
        assert expected_session_generation == client._active_session_generation
        reconnects.append((reason, category))
        client._stop_event.set()

    monkeypatch.setattr(client, "async_reconnect", record_reconnect)
    await client._maintenance_loop()

    assert reconnects == [
        ("Settings confirmation unavailable; renewing BLE session", "settings_recovery")
    ]
    assert len(fake.writes) == 1
    assert fake.writes[0][7] == 0xA1
    assert client._pending_settings_transaction is None
    assert client._settings_blocked_until_version == client._settings_version + 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
@pytest.mark.parametrize(
    "outcome",
    ["error", "cancel", "disconnect", "generation", "matched_error", "timeout"],
)
async def test_transaction_failed_write_requires_new_telemetry(
    group: str,
    outcome: str,
    notification_builder: Callable[[int, bytes], bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    entered = asyncio.Event()
    notification = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x12, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA1, 2, 0, 0, 0x03, 0x11)),
    )

    async def failing_write(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        entered.set()
        if outcome == "cancel":
            await asyncio.Event().wait()
        if outcome == "matched_error":
            client._notification_handler(
                fake_notification_characteristic(), bytearray(notification)
            )
        if outcome == "disconnect":
            fake.is_connected = False
            return
        if outcome == "generation":
            client._active_session_generation = 2
            return
        if outcome == "timeout":
            raise TimeoutError("ambiguous write")
        raise RuntimeError("ambiguous write")

    monkeypatch.setattr(fake, "write_gatt_char", failing_write)
    command = client.async_set_ac if group == "output" else client.async_set_eco
    task = asyncio.create_task(command(True))
    await entered.wait()
    if outcome == "cancel":
        task.cancel()
    error = (
        asyncio.CancelledError
        if outcome == "cancel"
        else NotConnectedError
        if outcome in {"disconnect", "generation"}
        else TimeoutError
        if outcome == "timeout"
        else RuntimeError
    )
    with pytest.raises(error):
        await task

    assert client._pending_output_transaction is None
    assert client._pending_settings_transaction is None
    if outcome == "generation":
        return
    blocked = (
        client._output_blocked_until_version
        if group == "output"
        else client._settings_blocked_until_version
    )
    version = client._status_version if group == "output" else client._settings_version
    assert blocked == version + 1
    with pytest.raises(client_module.StateUnavailableError):
        await command(False)
    assert fake.writes == []

    if outcome not in {"disconnect", "timeout"}:
        monkeypatch.undo()
        client._notification_handler(
            fake_notification_characteristic(), bytearray(notification)
        )
        await command(False)
        assert len(fake.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_transaction_contradiction_during_write_revokes_convergence(
    group: str,
    notification_builder: Callable[[int, bytes], bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    original_write = fake.write_gatt_char
    matching = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x12, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA1, 2, 0, 0, 0x03, 0x11)),
    )
    contradictory = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x10, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA0, 2, 0, 0, 0x03, 0x11)),
    )

    async def write_and_notify(*args: Any, **kwargs: Any) -> None:
        await original_write(*args, **kwargs)
        for notification in (matching, matching, contradictory):
            client._notification_handler(
                fake_notification_characteristic(), bytearray(notification)
            )

    monkeypatch.setattr(fake, "write_gatt_char", write_and_notify)
    command = client.async_set_ac if group == "output" else client.async_set_eco
    await command(True)
    if group == "output":
        pending: (
            client_module.PendingOutputTransaction
            | client_module.PendingSettingsTransaction
            | None
        ) = _pending_output_transaction(client)
    else:
        pending = _pending_settings_transaction(client)
    assert pending is not None
    assert pending.phase is client_module.TransactionPhase.AWAITING_CONFIRMATION
    with pytest.raises(client_module.StateUnavailableError, match="confirmation"):
        await command(False)
    assert len(fake.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_transaction_pre_send_notification_is_not_confirmation(
    group: str,
    notification_builder: Callable[[int, bytes], bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    encoder_name = (
        "encode_output_control" if group == "output" else "encode_settings_control"
    )
    encoder = getattr(client_module, encoder_name)
    notification = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x12, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA1, 2, 0, 0, 0x03, 0x11)),
    )

    def encode_and_notify(*args: Any, **kwargs: Any) -> bytes:
        client._notification_handler(
            fake_notification_characteristic(), bytearray(notification)
        )
        return encoder(*args, **kwargs)

    monkeypatch.setattr(client_module, encoder_name, encode_and_notify)
    command = client.async_set_ac if group == "output" else client.async_set_eco
    await command(True)
    pending = (
        client._pending_output_transaction
        if group == "output"
        else client._pending_settings_transaction
    )
    assert pending is not None
    assert pending.source_version == 1
    assert pending.phase is client_module.TransactionPhase.AWAITING_CONFIRMATION
    client._notification_handler(
        fake_notification_characteristic(), bytearray(notification)
    )
    assert _pending_output_transaction(client) is None
    assert client._pending_settings_transaction is None


@pytest.mark.asyncio
async def test_sequential_output_commands_use_confirmed_snapshot(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, fake = _connected_client()
    client._status = _status()
    client._status_monotonic = asyncio.get_running_loop().time()

    await client.async_set_ac(True)
    matching = notification_builder(0x01, bytes((0x12, 50, 0, 100, 0, 25, 0, 90)))
    client._notification_handler(
        fake_notification_characteristic(), bytearray(matching)
    )
    await client.async_set_dc(True)

    assert fake.writes[0][7] == 0x22
    assert fake.writes[1][7] == 0x23


@pytest.mark.asyncio
async def test_mixed_feature_profile_guards_writes_and_preserves_sibling_bits(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status(raw_flags=0x10)
    client._status_monotonic = now
    client._settings = _settings(raw_flags=0xA0)
    client._settings_monotonic = now
    original_capability = client_module.model_feature_capability
    allowed = {
        client_module.ModelFeature.AC_OUTPUT,
        client_module.ModelFeature.ECO_MODE,
    }

    def mixed_capability(support: Any, feature: Any) -> Any:
        capability = original_capability(support, feature)
        return replace(
            capability,
            production_authorized=feature in allowed,
            physical_presence=client_module.PhysicalPresence.PRESENT,
        )

    monkeypatch.setattr(client_module, "model_feature_capability", mixed_capability)
    with pytest.raises(client_module.StateUnavailableError):
        await client.async_set_dc(False)  # Denied no-op must be checked before no-op.
    with pytest.raises(client_module.StateUnavailableError):
        await client.async_set_dc(True)
    with pytest.raises(client_module.StateUnavailableError):
        await client.async_set_work_mode(WorkMode.MUTE)
    assert fake.writes == []

    await client.async_set_ac(True)
    assert fake.writes[-1][7] == 0x22  # Preserve the echoed light bit 0x20.
    pending = client._pending_output_transaction
    assert pending is not None
    assert pending.phase is client_module.TransactionPhase.AWAITING_CONFIRMATION
    output_confirmation = notification_builder(
        0x01, bytes((0x12, 50, 0, 100, 0, 25, 0, 0x12))
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(output_confirmation)
    )
    assert client._pending_output_transaction is None
    client._status = _status(ac_enabled=False, raw_flags=0x10)
    client._status_monotonic = asyncio.get_running_loop().time()
    await client.async_set_eco(True)
    assert fake.writes[-1][7] == 0xA1  # Preserve unrelated settings bits.
    settings_pending = client._pending_settings_transaction
    assert settings_pending is not None
    assert (
        settings_pending.phase is client_module.TransactionPhase.AWAITING_CONFIRMATION
    )
    settings_confirmation = notification_builder(
        0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11))
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_confirmation)
    )
    assert client._pending_settings_transaction is None


@pytest.mark.asyncio
async def test_stale_status_notification_does_not_clear_pending_output_transaction(
    status_frame: bytes,
) -> None:
    client, fake = _connected_client()
    client._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=True)
    client._status_monotonic = asyncio.get_running_loop().time()

    await client.async_set_ac(True)
    client._notification_handler(
        fake_notification_characteristic(), bytearray(status_frame)
    )
    with pytest.raises(client_module.StateUnavailableError, match="confirmation"):
        await client.async_set_dc(True)

    assert fake.writes[0][7] == 0x22
    assert len(fake.writes) == 1
    assert client._pending_output_transaction is not None


@pytest.mark.asyncio
async def test_consecutive_output_commands_handle_delayed_and_duplicate_confirmations(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, fake = _connected_client()
    client._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    client._status_monotonic = asyncio.get_running_loop().time()

    await client.async_set_ac(True)
    with pytest.raises(client_module.StateUnavailableError, match="confirmation"):
        await client.async_set_dc(True)
    ac_only = notification_builder(
        0x01, bytes((0x02, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78))
    )
    client._notification_handler(fake_notification_characteristic(), bytearray(ac_only))
    await client.async_set_dc(True)

    pending = client._pending_output_transaction
    assert pending is not None
    assert pending.target_ac is True
    assert pending.target_dc is True
    assert pending.target_light is False

    contradictory = notification_builder(
        0x01,
        bytes((0x02, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(contradictory)
    )
    assert client._pending_output_transaction is not None

    matching = notification_builder(
        0x01,
        bytes((0x03, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(matching)
    )
    assert _pending_output_transaction(client) is None

    client._notification_handler(
        fake_notification_characteristic(), bytearray(matching)
    )
    assert _pending_output_transaction(client) is None

    await client.async_set_light(True)
    assert fake.writes[-1][7] == 0x23


@pytest.mark.asyncio
async def test_output_timeout_blocks_dependent_writes_until_fresh_status(
    status_frame: bytes,
) -> None:
    client, fake = _connected_client()
    client._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=True)
    client._status_monotonic = asyncio.get_running_loop().time()

    await client.async_set_ac(True)
    pending = client._pending_output_transaction
    assert pending is not None
    client._pending_output_transaction = replace(
        pending,
        confirm_deadline_monotonic=asyncio.get_running_loop().time() - 1,
    )

    with pytest.raises(client_module.StateUnavailableError, match="timed out"):
        await client.async_set_dc(True)

    client._notification_handler(
        fake_notification_characteristic(), bytearray(status_frame)
    )
    await client.async_set_dc(False)
    assert len(fake.writes) == 2
