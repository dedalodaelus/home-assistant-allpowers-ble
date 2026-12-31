"""Advertisement and device identity contracts."""

from __future__ import annotations

from collections.abc import Callable

from time import monotonic
from types import SimpleNamespace

import pytest
from typing import cast

from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests._client_logic.support import (
    AllpowersBLEClient,
    _identity_conflicted,
    _last_rssi_publish_time,
    _set_pending_model_identity_generation,
    _set_pending_model_identity,
    _session_hardware_revision,
    _set_loop_time,
    _fake_home_assistant,
    _connected_client,
    _settings,
    _status,
    client_module,
    fake_notification_characteristic,
)


@pytest.mark.parametrize(
    "advertised_name",
    [None, "", "AA:BB:CC:DD:EE:FF", "ALLPOWERS", "BLE power station"],
)
@pytest.mark.parametrize("model_identity", ["AP R600 V2.0", "VOLIX P1800"])
def test_restart_identity_survives_unreliable_advertisements(
    model_identity: str,
    advertised_name: str | None,
) -> None:
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=model_identity,
        device_identity=model_identity,
        options=ConnectionOptions(),
    )
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()

    client.update_advertisement(SimpleNamespace(name=advertised_name, rssi=-55))

    support = client._runtime_model_support()
    assert support.verified
    assert support.profile == "r600-hw-0.3"
    assert support.capabilities.write_output_controls


@pytest.mark.asyncio
async def test_non_identifying_device_name_notification_preserves_identity(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, _ = _connected_client()
    persisted: list[str] = []
    client._model_identity_callback = persisted.append
    frame = notification_builder(0x35, b"Kitchen")

    client._notification_handler(fake_notification_characteristic(), bytearray(frame))

    support = client._runtime_model_support()
    assert support.verified
    assert support.profile == "r600-hw-0.3"
    assert not persisted


@pytest.mark.parametrize("device_name", ["AP R600 V2.0", "AP R600 V2.0 CE3A"])
def test_identifying_device_name_notification_persists_identity(
    device_name: str,
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, _ = _connected_client()
    client._device_identity = ""
    persisted: list[str] = []
    client._model_identity_callback = persisted.append
    frame = notification_builder(0x35, device_name.encode())

    client._notification_handler(fake_notification_characteristic(), bytearray(frame))

    assert persisted == ["R600"]
    assert client.snapshot().model_identity == "R600"


def test_passive_observations_toggle_hint_once_and_ignore_unsupported_names() -> None:
    passive_changes: list[bool] = []
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        passive_hint_callback=passive_changes.append,
        options=ConnectionOptions(),
    )

    assert client._observe_model_identity("AP S700 V2.0")
    assert bool(client._passive_hint)
    assert tuple(passive_changes) == (True,)
    assert not client._observe_model_identity("AP S700 V2.0")
    assert tuple(passive_changes) == (True,)

    client._observe_model_identity("AP S700")
    assert bool(client._passive_hint)
    assert tuple(passive_changes) == (True,)

    client._observe_model_identity("ALLPOWERS R600")
    assert not bool(client._passive_hint)
    assert tuple(passive_changes) == (True, False)


def test_passive_hint_persists_before_conflicted_identity_is_validated() -> None:
    passive_changes: list[bool] = []
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS",
        device_identity="",
        identity_conflicted=True,
        passive_hint_callback=passive_changes.append,
        options=ConnectionOptions(),
    )

    client._observe_model_identity("AP S700 V2.0")

    assert client._passive_hint
    assert client._identity_conflicted
    assert passive_changes == [True]


def test_s700_identity_is_adopted_after_a_same_device_address_change() -> None:
    identities: list[str] = []
    client, _ = _connected_client()
    client.address = "11:22:33:44:55:66"
    client._device_identity = ""
    client._advertised_name = "ALLPOWERS"
    client._passive_hint = True
    client._model_identity_callback = identities.append

    assert client._observe_model_identity("AP S700 V2.0")

    assert client._device_identity == "S700 V2.0"
    assert client._passive_hint
    assert identities == ["S700 V2.0"]


@pytest.mark.parametrize("device_name", ["AP R600 V2.0", "AP R600 V2.0 CE3A"])
def test_model_identity_persistence_waits_for_current_session_settings(
    device_name: str,
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, _ = _connected_client()
    client._device_identity = ""
    client._settings_monotonic = None
    persisted: list[str] = []
    client._model_identity_callback = persisted.append

    client.update_advertisement(SimpleNamespace(name=device_name, rssi=-61))
    assert client.snapshot().model_identity == "R600"
    assert not persisted

    frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(fake_notification_characteristic(), bytearray(frame))

    assert persisted == ["R600"]


@pytest.mark.parametrize(
    "stored_name", [None, "", "AA:BB:CC:DD:EE:FF", "Station Patio"]
)
def test_unverified_stored_identity_stays_read_only_until_valid_name(
    stored_name: str | None,
) -> None:
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=stored_name or "",
        device_identity=stored_name,
        options=ConnectionOptions(),
    )
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()

    assert not client._runtime_model_support().capabilities.write_output_controls

    client.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-55))

    support = client._runtime_model_support()
    assert support.verified
    assert support.capabilities.write_output_controls


def test_contradictory_model_advertisement_is_read_only_until_resolved() -> None:
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="AP R600 V2.0",
        device_identity="AP R600 V2.0",
        options=ConnectionOptions(),
    )
    client._activate_session_generation()
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()

    client.update_advertisement(SimpleNamespace(name="AP S300", rssi=-55))
    assert client.snapshot().model_identity == "R600"
    assert _identity_conflicted(client)
    assert not client._runtime_model_support().capabilities.write_output_controls

    client.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-55))
    assert not _identity_conflicted(client)
    assert client._runtime_model_support().capabilities.write_output_controls


@pytest.mark.parametrize(
    ("stored_identity", "contradictory_name"),
    [("R600", "VOLIX P1800"), ("VOLIX P1800", "R600")],
)
def test_verified_family_contradiction_stays_read_only_across_restart(
    stored_identity: str,
    contradictory_name: str,
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    persisted: dict[str, str | bool] = {
        "identity": stored_identity,
        "conflict": False,
    }
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=stored_identity,
        device_identity=stored_identity,
        options=ConnectionOptions(),
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
    )
    client._activate_session_generation()
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()

    client.update_advertisement(SimpleNamespace(name=contradictory_name, rssi=-55))

    assert persisted == {"identity": stored_identity, "conflict": True}
    assert client.snapshot().model_identity == stored_identity
    assert not client._runtime_model_support().capabilities.write_output_controls

    restarted = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=contradictory_name,
        device_identity=cast(str, persisted["identity"]),
        identity_conflicted=cast(bool, persisted["conflict"]),
        options=ConnectionOptions(),
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
    )
    restarted._activate_session_generation()
    restarted._connected = True
    restarted.update_advertisement(SimpleNamespace(name="AA:BB:CC:DD:EE:FF", rssi=-54))
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    restarted._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )

    assert persisted == {"identity": stored_identity, "conflict": True}
    assert restarted.snapshot().model_identity == stored_identity
    assert not restarted._runtime_model_support().capabilities.write_output_controls

    restarted.update_advertisement(SimpleNamespace(name=stored_identity, rssi=-54))
    assert persisted == {"identity": stored_identity, "conflict": False}
    assert restarted._runtime_model_support().capabilities.write_output_controls


@pytest.mark.parametrize("contradiction", ["AP S300", "AP S500", "AP S700"])
def test_identity_conflict_persists_across_restart_and_recovers_safely(
    contradiction: str,
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    persisted: dict[str, str | bool] = {"identity": "R600", "conflict": False}
    first_client, _ = _connected_client()
    first_client._model_identity_callback = lambda identity: persisted.update(
        identity=identity
    )
    first_client._identity_conflict_callback = lambda conflicted: persisted.update(
        conflict=conflicted
    )

    first_client.update_advertisement(SimpleNamespace(name=contradiction, rssi=-55))

    assert first_client.snapshot().model_identity == "R600"
    assert persisted == {"identity": "R600", "conflict": True}
    assert not first_client._runtime_model_support().capabilities.write_output_controls

    restarted = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=contradiction,
        device_identity=cast(str, persisted["identity"]),
        identity_conflicted=cast(bool, persisted["conflict"]),
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
        options=ConnectionOptions(),
    )
    restarted._connected = True
    restarted._active_session_generation = 2
    restarted.update_advertisement(SimpleNamespace(name="AA:BB:CC:DD:EE:FF", rssi=-54))
    assert restarted.snapshot().model_identity == "R600"
    assert not restarted._runtime_model_support().capabilities.write_output_controls

    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    restarted._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )
    assert restarted._identity_conflicted
    restarted.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-54))

    assert persisted == {"identity": "R600", "conflict": False}
    assert restarted.snapshot().model_identity == "R600"
    assert restarted._runtime_model_support().capabilities.write_output_controls


def test_new_rejected_observation_invalidates_pending_supported_identity(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        options=ConnectionOptions(),
    )
    client._connected = True

    client.update_advertisement(SimpleNamespace(name="AP S500", rssi=-55))
    client.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-55))
    client.update_advertisement(SimpleNamespace(name="AP S500", rssi=-55))

    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )

    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    support = client._runtime_model_support()
    assert not support.capabilities.write_output_controls
    assert not support.capabilities.write_settings_controls


def test_preconnection_identity_candidate_binds_to_next_gatt_session(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        identity_conflicted=True,
        options=ConnectionOptions(),
    )
    client._observe_model_identity("AP R600 V2.0")

    generation = client._activate_session_generation()

    assert client._pending_model_identity_generation == generation
    client._connected = True
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )

    assert client.snapshot().model_identity == "R600"
    assert not client.snapshot().identity_conflicted
    assert client._runtime_model_support().capabilities.write_output_controls


def test_pending_identity_from_previous_gatt_session_is_discarded(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        identity_conflicted=True,
        options=ConnectionOptions(),
    )
    client._session_generation_counter = 1
    client._active_session_generation = 1
    _set_pending_model_identity(client, "R600")
    _set_pending_model_identity_generation(client, 1)

    client._activate_session_generation()

    assert client._pending_model_identity is None
    client._connected = True
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )

    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls
    assert not client._runtime_model_support().capabilities.write_settings_controls


def test_pending_identity_is_not_validated_by_a_different_gatt_generation(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        identity_conflicted=True,
        options=ConnectionOptions(),
    )
    client._active_session_generation = 2
    client._pending_model_identity = "R600"
    client._pending_model_identity_generation = 1
    client._connected = True
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))

    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )

    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls
    assert not client._runtime_model_support().capabilities.write_settings_controls


@pytest.mark.parametrize("rejected_identity", ["AP S500", "AP S700"])
def test_first_rejected_identity_stays_recoverable_after_restart(
    rejected_identity: str,
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    persisted: dict[str, str | bool] = {"identity": "", "conflict": False}
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
        options=ConnectionOptions(),
    )
    client._activate_session_generation()
    client._connected = True

    client.update_advertisement(SimpleNamespace(name=rejected_identity, rssi=-55))
    client.update_advertisement(SimpleNamespace(name=rejected_identity, rssi=-55))

    assert persisted == {"identity": "", "conflict": True}
    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls

    restarted = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        device_identity=cast(str, persisted["identity"]),
        identity_conflicted=cast(bool, persisted["conflict"]),
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
        options=ConnectionOptions(),
    )
    restarted._activate_session_generation()
    restarted._connected = True
    restarted.update_advertisement(SimpleNamespace(name="AA:BB:CC:DD:EE:FF", rssi=-54))
    assert restarted.snapshot().model_identity == ""
    assert restarted.snapshot().identity_conflicted
    assert not restarted._runtime_model_support().capabilities.write_output_controls

    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    restarted._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )
    restarted.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-54))

    assert persisted == {"identity": "R600", "conflict": False}
    assert restarted.snapshot().model_identity == "R600"
    assert not restarted.snapshot().identity_conflicted
    assert restarted._runtime_model_support().capabilities.write_output_controls


def test_first_rejected_identity_latches_without_persistence_callbacks() -> None:
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        options=ConnectionOptions(),
    )

    client.update_advertisement(SimpleNamespace(name="AP S500", rssi=-55))

    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls


def test_missing_advertisement_does_not_promote_display_name() -> None:
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="AP R600 V2.0",
        device_identity="",
        options=ConnectionOptions(),
    )
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()

    client.update_advertisement(SimpleNamespace(name=None, rssi=None))

    assert client.snapshot().advertised_name == "AP R600 V2.0"
    assert client.snapshot().model_identity == ""
    assert not client._runtime_model_support().capabilities.write_output_controls


def test_identity_only_advertisement_emits_update_and_persists_once() -> None:
    persisted: list[str] = []
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="AP R600 V2.0",
        device_identity="",
        model_identity_callback=persisted.append,
        options=ConnectionOptions(),
    )
    updates: list[None] = []
    client._connected = True
    client._rssi = -55
    client._settings = _settings()
    client._settings_monotonic = monotonic()
    client.set_update_callback(lambda: updates.append(None))
    service_info = SimpleNamespace(name="AP R600 V2.0", rssi=-55)

    client.update_advertisement(service_info)
    client.update_advertisement(service_info)

    assert persisted == ["R600"]
    assert len(updates) == 1
    assert client.snapshot().model_identity == "R600"


def test_equivalent_r600_names_share_identity_and_persist_once() -> None:
    persisted: list[str] = []
    client = AllpowersBLEClient(
        hass=_fake_home_assistant(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="Unknown",
        device_identity="",
        model_identity_callback=persisted.append,
        options=ConnectionOptions(),
    )
    updates: list[None] = []
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()
    client.set_update_callback(lambda: updates.append(None))

    for name in (
        "AP R600 V2.0",
        "ALLPOWERS R600",
        "allpowers r600",
        "allpowers r600",
    ):
        client.update_advertisement(SimpleNamespace(name=name, rssi=-55))

    assert persisted == ["R600"]
    assert client.snapshot().model_identity == "R600"
    assert client.snapshot().advertised_name == "allpowers r600"
    assert len(updates) == 3


@pytest.mark.asyncio
async def test_cached_revision_cannot_authorize_after_reconnect_before_settings(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, fake = _connected_client()
    client._session_hardware_revision = ("0.3", 0x03)
    client._activate_session_generation()
    assert _session_hardware_revision(client) is None
    client._settings_monotonic = None
    client._status = _status()
    client._status_monotonic = monotonic()
    status_frame = notification_builder(0x01, bytes((0x10, 50, 0, 100, 0, 25, 0, 90)))
    client._notification_handler(
        fake_notification_characteristic(), bytearray(status_frame)
    )

    assert not client._runtime_model_support().capabilities.write_output_controls
    with pytest.raises(client_module.StateUnavailableError):
        await client.async_set_ac(True)
    assert not fake.writes

    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )
    assert client._runtime_model_support().capabilities.write_output_controls

    await client._disconnect_client()
    assert _session_hardware_revision(client) is None
    assert not client._runtime_model_support().capabilities.write_output_controls


def test_verified_revision_survives_twenty_minutes_of_status_only_telemetry(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    client, _ = _connected_client()
    now = 100.0
    _set_loop_time(client, lambda: now)
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    status_frame = notification_builder(0x01, bytes((0x10, 50, 0, 100, 0, 25, 0, 90)))

    client._notification_handler(
        fake_notification_characteristic(), bytearray(settings_frame)
    )
    client._notification_handler(
        fake_notification_characteristic(), bytearray(status_frame)
    )
    for _ in range(61):
        now += 20
        client._notification_handler(
            fake_notification_characteristic(), bytearray(status_frame)
        )

    assert client._settings_monotonic is not None
    assert now - client._settings_monotonic > 20 * 60
    assert not client._settings_are_fresh()
    assert client._runtime_model_support().capabilities.write_output_controls
    assert client._safe_output_snapshot() == (False, False, True)
    with pytest.raises(client_module.StateUnavailableError, match="fresh settings"):
        client._safe_settings_snapshot()


def test_update_advertisement_debounces_rssi_only_changes() -> None:
    client, _ = _connected_client()
    callbacks = 0
    now = 100.0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    def loop_time() -> float:
        return now

    client.set_update_callback(update)
    _set_loop_time(client, loop_time)

    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-60))
    assert callbacks == 1

    now += 1
    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-61))
    assert callbacks == 1

    now += 1
    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-63))
    assert callbacks == 2


def test_update_advertisement_publishes_rssi_after_max_interval() -> None:
    client, _ = _connected_client()
    callbacks = 0
    now = 10.0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    def loop_time() -> float:
        return now

    client.set_update_callback(update)
    _set_loop_time(client, loop_time)

    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-60))
    assert callbacks == 1

    now += 31.0
    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-61))
    assert callbacks == 2


def test_should_publish_rssi_handles_none_transitions() -> None:
    client, _ = _connected_client()
    now = 42.0

    def loop_time() -> float:
        return now

    _set_loop_time(client, loop_time)

    assert client._should_publish_rssi(None) is False

    client.__dict__["_last_published_rssi"] = -60
    assert client._should_publish_rssi(None) is True
    assert client._last_published_rssi is None
    assert _last_rssi_publish_time(client) == now
