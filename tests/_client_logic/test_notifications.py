"""Notification parsing and state update contracts."""

from __future__ import annotations

from collections.abc import Callable

import asyncio
from time import monotonic
from types import SimpleNamespace

import pytest
from typing import Any, cast

from tests.ha_stubs import FakeClient
from tests._client_logic.support import (
    NotConnectedError,
    _connected_client,
    _make_fake_disconnected_callback,
    _make_fake_notification_handler,
    _pending_output_transaction,
    _pending_settings_transaction,
    _set_fake_client,
    _set_loop_time,
    _settings,
    client_module,
    fake_notification_characteristic,
)


def test_notification_handler_updates_pending_transaction_error_paths(
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    client, _ = _connected_client()
    now = monotonic()

    client._pending_output_transaction = client_module.PendingOutputTransaction(
        session_generation=2,
        source_version=1,
        target_dc=True,
        target_ac=True,
        target_light=True,
        sent_monotonic=now,
        confirm_deadline_monotonic=now + 10,
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(status_frame)
    )
    assert _pending_output_transaction(client) is None

    client._pending_output_transaction = client_module.PendingOutputTransaction(
        session_generation=1,
        source_version=1,
        target_dc=True,
        target_ac=True,
        target_light=True,
        sent_monotonic=now - 20,
        confirm_deadline_monotonic=now - 10,
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(status_frame)
    )
    assert _pending_output_transaction(client) is None
    assert client._output_blocked_until_version is not None

    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=2,
        source_version=1,
        target=_settings(),
        sent_monotonic=now,
        confirm_deadline_monotonic=now + 10,
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )
    assert _pending_settings_transaction(client) is None

    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=1,
        target=_settings(),
        sent_monotonic=now - 20,
        confirm_deadline_monotonic=now - 10,
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )
    assert _pending_settings_transaction(client) is None
    assert client._settings_blocked_until_version is not None


def test_notification_handler_clears_pending_transactions_on_exact_match(
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    client, _ = _connected_client()
    now = monotonic()

    client._notification_handler(
        fake_notification_characteristic(), bytearray(status_frame)
    )
    assert client._status is not None
    client._pending_output_transaction = client_module.PendingOutputTransaction(
        session_generation=1,
        source_version=client._status_version,
        target_dc=client._status.dc_enabled,
        target_ac=client._status.ac_enabled,
        target_light=client._status.light_enabled,
        issuing_profile="r600-hw-0.3",
        sent_monotonic=now,
        confirm_deadline_monotonic=now + 10,
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(status_frame)
    )
    assert _pending_output_transaction(client) is None

    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )
    assert client._settings is not None
    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=client._settings_version,
        target=client._settings,
        sent_monotonic=now,
        confirm_deadline_monotonic=now + 10,
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )
    assert _pending_settings_transaction(client) is None


def test_notification_handler_keeps_pending_settings_when_confirmation_mismatches(
    settings_frame: bytes,
) -> None:
    client, _ = _connected_client()
    now = monotonic()

    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=1,
        target=_settings(raw_flags=0xFF),
        sent_monotonic=now,
        confirm_deadline_monotonic=now + 10,
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )

    assert client._pending_settings_transaction is not None


@pytest.mark.asyncio
async def test_callback_factories_ignore_stale_generation_and_client_mismatch(
    status_frame: bytes,
) -> None:
    client, _ = _connected_client()
    loop = asyncio.get_running_loop()
    first = FakeClient()
    second = FakeClient()

    client._loop = loop
    _set_fake_client(client, first)
    client._active_session_generation = 1

    stale_disconnect = _make_fake_disconnected_callback(client, 2)
    stale_disconnect(first)
    await asyncio.sleep(0)
    assert not client._disconnect_event.is_set()

    wrong_client_disconnect = _make_fake_disconnected_callback(client, 1)
    wrong_client_disconnect(second)
    await asyncio.sleep(0)
    assert not client._disconnect_event.is_set()

    stale_notify = _make_fake_notification_handler(client, 2, first)
    stale_notify(fake_notification_characteristic(), bytearray(status_frame))
    assert client._status is None

    wrong_client_notify = _make_fake_notification_handler(client, 1, second)
    wrong_client_notify(fake_notification_characteristic(), bytearray(status_frame))
    assert client._status is None


def test_callback_factory_ignores_disconnect_when_loop_is_missing() -> None:
    client, _ = _connected_client()
    client._loop = None
    fake = FakeClient()
    _set_fake_client(client, fake)
    client._active_session_generation = 1

    callback = _make_fake_disconnected_callback(client, 1)
    callback(fake)

    assert not client._disconnect_event.is_set()


@pytest.mark.asyncio
async def test_write_rejects_session_change_after_transport_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, fake = _connected_client()

    async def write_and_swap(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        client._active_session_generation = 2

    monkeypatch.setattr(fake, "write_gatt_char", write_and_swap)

    with pytest.raises(NotConnectedError, match="session changed"):
        await client._write_frame_unlocked(b"test")


@pytest.mark.asyncio
async def test_notification_updates_status_settings_and_counters(
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    client, _ = _connected_client()
    callbacks = 0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    client.set_update_callback(update)
    client._notification_handler(
        fake_notification_characteristic(), bytearray(status_frame)
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )
    snapshot = client.snapshot()

    assert snapshot.status is not None
    assert snapshot.settings is not None
    assert snapshot.statistics.notifications == 2
    assert snapshot.statistics.valid_packets == 2
    assert client._ready_event.is_set()
    assert callbacks == 2


def test_fragmented_extended_status_cannot_supply_fresh_client_state(
    notification_builder: Callable[[int, bytes], bytes],
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    client, _ = _connected_client()
    _set_loop_time(client, lambda: 100.0)
    original_settings = client._settings
    original_status_version = client._status_version
    original_settings_version = client._settings_version
    outer_status = bytes((0x00, 50, 0, 0, 0, 0, 0, 120))
    payload = (outer_status + status_frame + settings_frame).ljust(128, b"\x00")
    outer_frame = notification_builder(0x01, payload)
    cut = 7 + len(outer_status) + len(status_frame) + len(settings_frame)

    client._notification_handler(
        fake_notification_characteristic(), bytearray(outer_frame[:cut])
    )

    assert client._status is None
    assert client._settings is original_settings
    assert client._status_version == original_status_version
    assert client._settings_version == original_settings_version
    assert client.snapshot().statistics.valid_packets == 0
    with pytest.raises(client_module.StateUnavailableError):
        client._safe_output_snapshot()

    client._notification_handler(
        fake_notification_characteristic(), bytearray(outer_frame[cut:])
    )

    assert cast(Any, client._status).battery_percent == 50
    assert client._settings is original_settings
    assert client._status_version == original_status_version + 1
    assert client._settings_version == original_settings_version
    assert client.snapshot().statistics.valid_packets == 1
    assert client._safe_output_snapshot() == (False, False, False)


def test_recovered_statuses_update_client_freshness_once(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, _ = _connected_client()
    now = [100.0]
    _set_loop_time(client, lambda: now[0])
    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    first_status = bytes.fromhex("A5 65 B1 00 01 08 01 00 32 00 64 00 32 00 78 65")
    second_status = notification_builder(
        0x01,
        bytes((0x00, 62, 0, 155, 0, 44, 0, 90)),
    )
    split = len(second_status) // 2

    client._notification_handler(
        fake_notification_characteristic(),
        bytearray(invalid_prefix + first_status + second_status[:split]),
    )
    assert client._status is None
    assert client._status_version == 0
    assert client.snapshot().statistics.valid_packets == 0

    client._notification_handler(
        fake_notification_characteristic(), bytearray(second_status[split:])
    )
    assert cast(Any, client._status).battery_percent == 62
    assert client._status_version == 2
    assert client._session_status_notification_count == 2
    assert client._status_monotonic == 100.0
    assert client.snapshot().statistics.valid_packets == 2

    now[0] = 101.0
    next_status = notification_builder(
        0x01,
        bytes((0x10, 41, 0, 75, 0, 25, 0, 60)),
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(next_status)
    )
    assert cast(Any, client._status).battery_percent == 41
    assert client._status_version == 3
    assert client._session_status_notification_count == 3
    assert client._status_monotonic == 101.0
    assert client.snapshot().statistics.valid_packets == 3


def test_invalid_notification_updates_protocol_errors(status_frame: bytes) -> None:
    client, _ = _connected_client()
    invalid = bytearray(status_frame)
    invalid[-1] ^= 1

    client._notification_handler(fake_notification_characteristic(), invalid)

    assert client.snapshot().statistics.parser_discards == len(status_frame)
    assert client.snapshot().statistics.protocol_errors == 1
    assert client.snapshot().statistics.valid_packets == 0


def test_noise_notification_updates_only_parser_discards(status_frame: bytes) -> None:
    client, _ = _connected_client()

    client._notification_handler(
        fake_notification_characteristic(), bytearray(b"noise" + status_frame)
    )

    assert client.snapshot().statistics.parser_discards == len(b"noise")
    assert client.snapshot().statistics.protocol_errors == 0
    assert client.snapshot().statistics.valid_packets == 1


@pytest.mark.asyncio
async def test_device_name_notification_updates_name(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, _ = _connected_client()
    frame = notification_builder(0x35, b"Living room R600")

    client._notification_handler(fake_notification_characteristic(), bytearray(frame))

    assert client.advertised_name == "Living room R600"


@pytest.mark.asyncio
async def test_device_name_notification_ignores_empty_name(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, _ = _connected_client()
    original_name = client.advertised_name
    frame = notification_builder(0x35, b"\x00\x00")

    client._notification_handler(fake_notification_characteristic(), bytearray(frame))

    assert client.advertised_name == original_name


def test_notification_handler_without_packets_or_discards_skips_emit_update() -> None:
    class IdleDecoder:
        def __init__(self) -> None:
            self.discarded_frames = 0
            self.discarded_bytes = 0

        def feed(self, data: bytearray) -> list[object]:
            del data
            return []

    client, _ = _connected_client()
    callbacks = 0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    client.__dict__["_decoder"] = IdleDecoder()
    client.set_update_callback(update)
    client._notification_handler(fake_notification_characteristic(), bytearray(b"noop"))

    assert callbacks == 0


def test_notification_handler_with_only_byte_discards_emits_update() -> None:
    class ByteDiscardDecoder:
        def __init__(self) -> None:
            self.discarded_frames = 0
            self.discarded_bytes = 0

        def feed(self, data: bytearray) -> list[object]:
            self.discarded_bytes += len(data)
            return []

    client, _ = _connected_client()
    callbacks = 0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    client.__dict__["_decoder"] = ByteDiscardDecoder()
    client.set_update_callback(update)
    client._notification_handler(fake_notification_characteristic(), bytearray(b"noop"))

    assert callbacks == 1
    assert client.snapshot().statistics.parser_discards == len(b"noop")
    assert client.snapshot().statistics.protocol_errors == 0


def test_update_advertisement_emits_only_on_change() -> None:
    client, _ = _connected_client()
    callbacks = 0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    client.set_update_callback(update)
    info = SimpleNamespace(name="R600 New", rssi=-61)
    client.update_advertisement(info)
    client.update_advertisement(info)

    assert client.advertised_name == "R600 New"
    assert client.snapshot().rssi == -61
    assert callbacks == 1
    assert client._advertisement_generation == 2
    assert not client._advertisement_event.is_set()
