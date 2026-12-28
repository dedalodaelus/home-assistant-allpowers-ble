"""Client-level checks for permanent per-runtime write revocation."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from time import monotonic
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.device_client.maintenance import (
    _handle_due_settings_keepalive,
)
from custom_components.allpowers_ble.device_client.model_support import (
    ModelFeature,
    PhysicalPresence,
)
from custom_components.allpowers_ble.device_client.models import (
    CandidatePolicy,
    ConnectedRoute,
)
from custom_components.allpowers_ble.const import NOTIFY_UUID, SERVICE_UUID, WRITE_UUID
from custom_components.allpowers_ble.protocol import (
    StateUnavailableError,
    StatusData,
    WorkMode,
)
from tests._client_runtime.support import connect_fake, make_client
from tests.ha_stubs import FakeClient
from tests.helpers import settings, status


def _connected_r600(
    *, keepalive: bool = False, car_charger: bool = False
) -> tuple[Any, FakeClient]:
    client = make_client(
        ConnectionOptions(
            settings_keepalive=keepalive,
            settings_keepalive_interval=60,
            enable_car_charger=car_charger,
        )
    )
    transport = connect_fake(client)
    now = monotonic()
    client._status = status()
    client._status_monotonic = now
    client._settings = settings()
    client._settings_monotonic = now
    client.__dict__["_schedule_status_refresh"] = lambda: None
    return client, transport


def test_write_authority_revocation_is_idempotent() -> None:
    client = make_client()
    updates: list[None] = []
    client.set_update_callback(lambda: updates.append(None))

    client.revoke_write_authority()
    client.revoke_write_authority()

    assert client.write_authority_revoked
    assert updates == [None]


@pytest.mark.asyncio
async def test_hil_candidate_is_blocked_at_shared_write_boundary() -> None:
    """An otherwise eligible HIL command cannot pass a revoked runtime."""
    client, transport = _connected_r600()
    model = "SYNTHETIC TEST MODEL"
    profile = "synthetic-v1"
    feature = ModelFeature.DC_OUTPUT
    support = SimpleNamespace(model=model, profile=profile)

    def semantic_validator(active_profile: str, current_status: StatusData) -> bool:
        return active_profile == profile and isinstance(current_status, StatusData)

    client._runtime_model_support = lambda: support
    client._model_feature_capability = lambda *_args: SimpleNamespace(
        hil_candidate_eligible=True,
        physical_presence=PhysicalPresence.PRESENT,
        production_authorized=False,
    )
    client._session_hardware_revision = ("test-hw", 1)
    client._settings = settings(firmware_version="1.1")
    client._settings_monotonic = monotonic()
    client._connected_route = (
        1,
        ConnectedRoute("local_adapter", "bluez", "bluez_device_path"),
    )
    policy = CandidatePolicy(
        model,
        "test-hw",
        "1.1",
        profile,
        feature,
        (SERVICE_UUID, WRITE_UUID, NOTIFY_UUID),
        PhysicalPresence.PRESENT,
        semantic_validator,
    )
    client._hil_candidate_policy_provider = lambda: {
        (model, "test-hw", "1.1", feature): policy
    }
    client.revoke_write_authority()

    with pytest.raises(StateUnavailableError, match="Write authority was revoked"):
        await client.async_hil_set_output(
            feature,
            False,
            expected_generation=1,
            semantic_validator=semantic_validator,
            expected_model=model,
            expected_hardware="test-hw",
            expected_firmware="1.1",
        )

    assert transport.writes == []
    assert client._pending_output_transaction is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "before", "after", "change_state"),
    [
        (
            "ac",
            lambda client: client.async_set_ac(True),
            lambda client: client.async_set_ac(False),
            lambda client: setattr(client, "_status", status(ac_enabled=True)),
        ),
        (
            "dc",
            lambda client: client.async_set_dc(False),
            lambda client: client.async_set_dc(True),
            lambda client: setattr(client, "_status", status(dc_enabled=False)),
        ),
        (
            "light",
            lambda client: client.async_set_light(False),
            lambda client: client.async_set_light(True),
            lambda client: setattr(client, "_status", status(light_enabled=False)),
        ),
        (
            "eco",
            lambda client: client.async_set_eco(False),
            lambda client: client.async_set_eco(True),
            lambda client: setattr(client, "_settings", settings(eco_enabled=False)),
        ),
        (
            "work_mode",
            lambda client: client.async_set_work_mode(WorkMode.FAST),
            lambda client: client.async_set_work_mode(WorkMode.STANDARD),
            lambda client: setattr(
                client, "_settings", settings(work_mode=WorkMode.FAST)
            ),
        ),
        (
            "eco_timeout",
            lambda client: client.async_set_eco_timeout(6),
            lambda client: client.async_set_eco_timeout(4),
            lambda client: setattr(client, "_settings", settings(eco_timeout_hours=6)),
        ),
        (
            "car_charger",
            lambda client: client.async_set_car_charger(True),
            lambda client: client.async_set_car_charger(False),
            lambda client: setattr(
                client, "_settings", settings(car_charger_enabled=True)
            ),
        ),
        (
            "manual_keepalive",
            lambda client: client.async_send_settings_keepalive(),
            lambda client: client.async_send_settings_keepalive(),
            lambda client: None,
        ),
    ],
)
async def test_every_control_group_is_blocked_after_revocation(
    name: str,
    before: Any,
    after: Any,
    change_state: Any,
) -> None:
    """Each public write sends before revocation and none after it."""
    client, transport = _connected_r600(
        keepalive=name == "manual_keepalive", car_charger=name == "car_charger"
    )

    await before(client)
    assert len(transport.writes) == 1, name
    client._pending_output_transaction = None
    client._pending_settings_transaction = None
    change_state(client)
    client._status_monotonic = monotonic()
    client._settings_monotonic = monotonic()

    client.revoke_write_authority()
    assert client.write_authority_revoked
    with pytest.raises(StateUnavailableError, match="Write authority was revoked"):
        await after(client)

    assert len(transport.writes) == 1, name
    assert client._pending_output_transaction is None
    assert client._pending_settings_transaction is None


@pytest.mark.asyncio
async def test_queued_settings_write_is_rejected_after_revocation() -> None:
    client, transport = _connected_r600()
    await client._operation_lock.acquire()
    queued = asyncio.create_task(client.async_set_eco(False))
    await asyncio.sleep(0)
    client.revoke_write_authority()
    client._operation_lock.release()

    with pytest.raises(StateUnavailableError, match="Write authority was revoked"):
        await queued

    assert transport.writes == []
    assert client._pending_output_transaction is None
    assert client._pending_settings_transaction is None


@pytest.mark.asyncio
async def test_automatic_keepalive_waiting_for_lock_exits_quietly() -> None:
    client, transport = _connected_r600(keepalive=True)
    await client._operation_lock.acquire()
    queued = asyncio.create_task(
        client.async_send_settings_keepalive(
            expected_session_generation=1, automatic=True
        )
    )
    await asyncio.sleep(0)
    client.revoke_write_authority()
    client._operation_lock.release()

    await queued

    assert transport.writes == []
    assert client._pending_settings_transaction is None


@pytest.mark.asyncio
async def test_revocation_stops_keepalive_recovery_but_preserves_status_polling() -> (
    None
):
    client, transport = _connected_r600(keepalive=True)
    client._initial_settings_keepalive_pending = False
    client._last_settings_keepalive_monotonic = monotonic() - 120
    client.revoke_write_authority()

    assert client._settings_keepalive_deadline(monotonic()) is None
    action_taken, maintenance_poll_id = await _handle_due_settings_keepalive(
        client, monotonic()
    )
    assert not action_taken
    assert maintenance_poll_id is None
    assert transport.writes == []
    await client.async_request_status()

    from custom_components.allpowers_ble.client import encode_status_request

    assert transport.writes == [encode_status_request()]
    assert transport.disconnect_calls == 0


@pytest.mark.asyncio
async def test_permissive_options_do_not_restore_revoked_authority() -> None:
    client, transport = _connected_r600()
    client.revoke_write_authority()
    await client.async_apply_options(
        replace(client.options, enable_car_charger=True, settings_keepalive=True)
    )

    with pytest.raises(StateUnavailableError, match="Write authority was revoked"):
        await client.async_set_eco(False)

    assert client.write_authority_revoked
    assert transport.writes == []
