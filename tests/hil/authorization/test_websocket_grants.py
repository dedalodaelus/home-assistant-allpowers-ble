"""WebSocket grant execution, replay prevention, and connection lifecycle."""

from __future__ import annotations

import asyncio
from typing import Any, cast
from types import SimpleNamespace

import pytest

from custom_components.allpowers_ble.hil import write as hil_write
from custom_components.allpowers_ble.const import NOTIFY_UUID, SERVICE_UUID, WRITE_UUID
from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.device_client.model_support import (
    ModelFeature,
    PhysicalPresence,
)
from tests._client_logic.support import (
    _connected_client,
    _set_runtime_model_support,
    _set_schedule_status_refresh,
    _settings,
    _status,
    fake_notification_characteristic,
)

from tests.hil.support.write_grants import _Connection, _FakeHass, _api_harness


async def _call_ws(handler: Any, *args: Any) -> Any:
    return await cast(Any, handler)(*args)


@pytest.mark.asyncio
async def test_websocket_authorize_execute_replay_revoke_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    support = SimpleNamespace(model="SYNTHETIC", profile="synthetic-v1")
    calls = []

    class Client:
        active_session_generation = 5
        is_connected = True
        has_pending_transaction = False
        _connected_route = (5, SimpleNamespace(observed_route="local_adapter"))

        async def async_hil_set_output(
            self: Any, feature: Any, target: Any, **kwargs: Any
        ) -> Any:
            calls.append((feature, target, kwargs))
            return {
                "outcome": "confirmed",
                "feature": feature.value,
                "source": False,
                "target": target,
                "confirmed": True,
            }

    settings = SimpleNamespace(hardware_version="9.1", firmware_version="test-fw")
    coordinator = SimpleNamespace(
        data=SimpleNamespace(
            session_hardware_version="9.1",
            settings=settings,
            identity_conflicted=False,
        ),
        settings_are_fresh=True,
        status_is_fresh=True,
    )
    hass = _FakeHass(SimpleNamespace(client=Client(), coordinator=coordinator))
    monkeypatch.setattr(
        hil_write, "runtime_model_support", lambda _coordinator: support
    )
    monkeypatch.setattr(
        hil_write,
        "model_feature_capability",
        lambda _support, feature: SimpleNamespace(
            hil_candidate_eligible=True, physical_presence=PhysicalPresence.PRESENT
        ),
    )

    def validator(_profile: Any, _status: Any) -> Any:
        return True

    policy = hil_write.CandidatePolicy(
        model="SYNTHETIC",
        hardware="9.1",
        firmware="test-fw",
        profile="synthetic-v1",
        feature=ModelFeature.DC_OUTPUT,
        gatt_contract=(SERVICE_UUID, WRITE_UUID, NOTIFY_UUID),
        physical_presence=PhysicalPresence.PRESENT,
        semantic_validator=validator,
    )
    monkeypatch.setattr(
        hil_write,
        "CANDIDATE_POLICIES",
        {("SYNTHETIC", "9.1", "test-fw", ModelFeature.DC_OUTPUT): policy},
    )
    connection = _Connection()
    authorize = {
        "id": 1,
        "entry_id": "entry-a",
        "feature": "dc_output",
        "target": True,
    }
    await _call_ws(
        hil_write.ws_write_authorize, cast(Any, hass), cast(Any, connection), authorize
    )
    token = connection.results[-1][1]["token"]
    await _call_ws(
        hil_write.ws_write_execute,
        cast(Any, hass),
        cast(Any, connection),
        {"id": 2, "entry_id": "entry-a", "token": token},
    )
    assert connection.results[-1][1]["outcome"] == "confirmed"
    assert calls and calls[0][0] is ModelFeature.DC_OUTPUT
    assert not hil_write.store(cast(Any, hass)).grants

    await _call_ws(
        hil_write.ws_write_execute,
        cast(Any, hass),
        cast(Any, connection),
        {"id": 3, "entry_id": "entry-a", "token": token},
    )
    assert connection.errors[-1][1] == "invalid_grant"

    await _call_ws(
        hil_write.ws_write_authorize, cast(Any, hass), cast(Any, connection), authorize
    )
    unused = connection.results[-1][1]["token"]
    await _call_ws(
        hil_write.ws_write_revoke,
        cast(Any, hass),
        cast(Any, connection),
        {"id": 4, "token": unused},
    )
    assert connection.results[-1][1]["revoked"] is True
    await _call_ws(
        hil_write.ws_write_revoke,
        cast(Any, hass),
        cast(Any, connection),
        {"id": 5, "token": unused},
    )
    assert connection.results[-1][1]["revoked"] is False


@pytest.mark.asyncio
async def test_closed_connection_revokes_unused_grant_and_new_session_cannot_reuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hass, _support, _policy = _api_harness(monkeypatch)
    authorize = {
        "id": 1,
        "entry_id": "entry-a",
        "feature": "dc_output",
        "target": True,
    }
    connection_a = _Connection()
    await _call_ws(hil_write.ws_write_authorize, hass, connection_a, authorize)
    token = connection_a.results[-1][1]["token"]
    session_a = hil_write._connection_session(
        cast(Any, hass), connection_a, create=False
    )
    assert session_a is not None
    session_cleanup = hil_write._connection_session_cleanup(connection_a)
    assert session_cleanup is not None and session_cleanup.is_active()
    assert token in hil_write.store(cast(Any, hass)).grants

    connection_a.subscriptions[hil_write._SESSION_SUBSCRIPTION_KEY]()
    assert not session_cleanup.is_active()
    assert token not in hil_write.store(cast(Any, hass)).grants

    connection_b = _Connection()
    session_b = hil_write._connection_session(
        cast(Any, hass), connection_b, create=True
    )
    assert session_b is not None
    assert session_b != session_a
    await _call_ws(
        hil_write.ws_write_execute,
        hass,
        connection_b,
        {"id": 2, "entry_id": "entry-a", "token": token},
    )
    assert connection_b.errors[-1][1] == "invalid_grant"
    assert (
        hass.config_entries.async_get_entry(
            "entry-a"
        ).runtime_data.client.execution_calls
        == 0
    )


@pytest.mark.asyncio
async def test_concurrent_execute_consumes_grant_before_ble_await(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hass, _support, _policy = _api_harness(monkeypatch)
    entry = hass.config_entries.async_get_entry("entry-a")
    client = entry.runtime_data.client
    connection = _Connection()
    session_id = hil_write._connection_session(cast(Any, hass), connection, create=True)
    assert session_id is not None
    grant = hil_write.store(cast(Any, hass)).issue(
        connection_id=session_id,
        user_id=connection.user.id,
        entry_id="entry-a",
        identity="SYNTHETIC",
        hardware="9.1",
        firmware="test-fw",
        generation=5,
        feature="dc_output",
        target=True,
    )
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def delayed_execute(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return {"outcome": "confirmed", "feature": "dc_output", "confirmed": True}

    client.async_hil_set_output = delayed_execute
    message = {"id": 22, "entry_id": "entry-a", "token": grant.token}
    first = asyncio.create_task(
        _call_ws(
            hil_write.ws_write_execute, cast(Any, hass), cast(Any, connection), message
        )
    )
    await started.wait()
    await _call_ws(
        hil_write.ws_write_execute,
        cast(Any, hass),
        cast(Any, connection),
        {**message, "id": 23},
    )
    assert calls == 1
    assert connection.errors[-1][1] == "invalid_grant"
    release.set()
    await first
    assert calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_failure", [False, True])
async def test_websocket_grant_executes_exact_packet_on_fake_ble(
    notification_builder: Any, monkeypatch: pytest.MonkeyPatch, transport_failure: bool
) -> None:
    """Exercise authorize, one-shot consume, fake GATT TX and readback together."""
    from time import monotonic
    from bleak.exc import BleakError

    from custom_components.allpowers_ble.const import (
        NOTIFY_UUID,
        SERVICE_UUID,
        WRITE_UUID,
    )
    from custom_components.allpowers_ble.protocol import encode_output_control
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute

    client, fake_ble = _connected_client()
    client._status = _status()
    client._status_monotonic = monotonic()
    client._settings = _settings(firmware_version="test-fw")
    client._settings_monotonic = monotonic()
    client._session_hardware_revision = ("test-hw", 1)
    client._connected_route = (
        1,
        ConnectedRoute("local_adapter", "bluez", cast(Any, "synthetic-device-path")),
    )
    _set_schedule_status_refresh(client, lambda: None)
    support = SimpleNamespace(model="SYNTHETIC TEST MODEL", profile="synthetic-v1")
    _set_runtime_model_support(client, support)
    coordinator = SimpleNamespace(
        data=SimpleNamespace(
            session_hardware_version="test-hw",
            settings=_settings(firmware_version="test-fw"),
            identity_conflicted=False,
        ),
        settings_are_fresh=True,
        status_is_fresh=True,
    )
    hass = _FakeHass(SimpleNamespace(client=client, coordinator=coordinator))
    monkeypatch.setattr(
        hil_write, "runtime_model_support", lambda _coordinator: support
    )
    monkeypatch.setattr(
        hil_write,
        "model_feature_capability",
        lambda _support, feature: SimpleNamespace(
            hil_candidate_eligible=True, physical_presence=PhysicalPresence.PRESENT
        ),
    )
    monkeypatch.setattr(
        client_module,
        "model_feature_capability",
        lambda _support, feature: SimpleNamespace(
            hil_candidate_eligible=True, physical_presence=PhysicalPresence.PRESENT
        ),
    )

    def validator(profile: Any, status: Any) -> Any:
        return profile == "synthetic-v1" and isinstance(status, type(_status()))

    policy = hil_write.CandidatePolicy(
        model=support.model,
        hardware="test-hw",
        firmware="test-fw",
        profile=support.profile,
        feature=ModelFeature.DC_OUTPUT,
        gatt_contract=(SERVICE_UUID, WRITE_UUID, NOTIFY_UUID),
        physical_presence=PhysicalPresence.PRESENT,
        semantic_validator=validator,
    )
    monkeypatch.setattr(
        hil_write,
        "CANDIDATE_POLICIES",
        {(support.model, "test-hw", "test-fw", ModelFeature.DC_OUTPUT): policy},
    )
    packet = notification_builder(0x01, bytes((0x11, 50, 0, 100, 0, 25, 0, 90)))
    original_write = fake_ble.write_gatt_char

    async def write_and_confirm(
        characteristic: Any, data: Any, *, response: Any
    ) -> Any:
        await original_write(characteristic, data, response=response)
        if transport_failure:
            raise BleakError("synthetic transport failure after write")
        client._notification_handler(
            fake_notification_characteristic(), bytearray(packet)
        )

    monkeypatch.setattr(fake_ble, "write_gatt_char", write_and_confirm)
    connection = _Connection()
    await _call_ws(
        hil_write.ws_write_authorize,
        cast(Any, hass),
        cast(Any, connection),
        {
            "id": 30,
            "entry_id": "entry-a",
            "feature": "dc_output",
            "target": True,
        },
    )
    token = connection.results[-1][1]["token"]
    await _call_ws(
        hil_write.ws_write_execute,
        cast(Any, hass),
        cast(Any, connection),
        {"id": 31, "entry_id": "entry-a", "token": token},
    )
    assert fake_ble.writes == [encode_output_control(dc=True, ac=False, light=True)]
    assert connection.results[-1][1]["outcome"] == (
        "inconclusive" if transport_failure else "confirmed"
    )
    assert connection.results[-1][1]["confirmed"] is (not transport_failure)
    assert token not in hil_write.store(cast(Any, hass)).grants
    await _call_ws(
        hil_write.ws_write_revoke,
        cast(Any, hass),
        cast(Any, connection),
        {"id": 32, "token": token},
    )
    assert connection.results[-1][1]["revoked"] is False
