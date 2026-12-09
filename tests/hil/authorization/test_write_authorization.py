"""Fail-closed authorization and result handling for HIL writes."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble.hil import write as hil_write
from custom_components.allpowers_ble.device_client.model_support import (
    ModelFeature,
    PhysicalPresence,
)

from tests.hil.support.write_grants import _Connection, _FakeHass, _api_harness, _issue


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        "non_admin",
        "bad_entry_id",
        "not_ready",
        "empty_policy",
        "disconnected",
        "identity_conflict",
        "stale_status",
        "pending_transaction",
        "missing_generation",
        "missing_route",
        "wrong_route_generation",
        "unverified_route",
        "invalid_target",
        "wrong_presence",
        "wrong_gatt",
        "wrong_policy_identity",
        "catalog_ineligible",
        "non_boolean_target",
        "capacity",
    ],
)
async def test_authorize_denials_are_fail_closed(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hass, _support, policy = _api_harness(monkeypatch)
    typed_hass = cast(HomeAssistant, hass)
    entry = hass.config_entries.async_get_entry("entry-a")
    client = entry.runtime_data.client
    client = entry.runtime_data.client
    message = {
        "id": 17,
        "entry_id": "entry-a",
        "feature": "dc_output",
        "target": True,
    }
    connection = _Connection(admin=failure != "non_admin")

    if failure == "bad_entry_id":
        message["entry_id"] = "bad/id"
    elif failure == "not_ready":
        hass.config_entries.async_get_entry = lambda _entry_id: None
    elif failure == "empty_policy":
        monkeypatch.setattr(hil_write, "CANDIDATE_POLICIES", {})
    elif failure == "disconnected":
        client.is_connected = False
    elif failure == "identity_conflict":
        entry.runtime_data.coordinator.data.identity_conflicted = True
    elif failure == "stale_status":
        entry.runtime_data.coordinator.status_is_fresh = False
    elif failure == "pending_transaction":
        client.has_pending_transaction = True
    elif failure == "missing_generation":
        client.active_session_generation = None
    elif failure == "missing_route":
        client._connected_route = None
    elif failure == "wrong_route_generation":
        client._connected_route = (3, SimpleNamespace(observed_route="local_adapter"))
    elif failure == "unverified_route":
        client._connected_route = (5, SimpleNamespace(observed_route="unverified"))
    elif failure == "invalid_target":
        message["target"] = {"enabled": True}
    elif failure == "wrong_presence":
        monkeypatch.setattr(
            hil_write,
            "CANDIDATE_POLICIES",
            {
                ("SYNTHETIC", "9.1", "test-fw", ModelFeature.DC_OUTPUT): replace(
                    policy, physical_presence=PhysicalPresence.UNKNOWN
                )
            },
        )
    elif failure == "wrong_gatt":
        monkeypatch.setattr(
            hil_write,
            "CANDIDATE_POLICIES",
            {
                ("SYNTHETIC", "9.1", "test-fw", ModelFeature.DC_OUTPUT): replace(
                    policy, gatt_contract=("wrong", "wrong", "wrong")
                )
            },
        )
    elif failure == "wrong_policy_identity":
        monkeypatch.setattr(
            hil_write,
            "CANDIDATE_POLICIES",
            {
                ("SYNTHETIC", "9.1", "test-fw", ModelFeature.DC_OUTPUT): replace(
                    policy, profile="another-profile"
                )
            },
        )
    elif failure == "catalog_ineligible":
        monkeypatch.setattr(
            hil_write,
            "model_feature_capability",
            lambda _support, _feature: SimpleNamespace(
                hil_candidate_eligible=False,
                physical_presence=PhysicalPresence.PRESENT,
            ),
        )
    elif failure == "non_boolean_target":
        message["target"] = 1
    elif failure == "capacity":
        store = hil_write.store(typed_hass)
        for _ in range(hil_write.MAX_OUTSTANDING_GRANTS):
            _issue(store)

    await cast(Any, hil_write.ws_write_authorize)(
        cast(Any, hass), cast(Any, connection), message
    )
    assert connection.results == []
    assert connection.errors
    assert (
        not any(
            grant.entry_id == "entry-a"
            for grant in hil_write.store(typed_hass).grants.values()
        )
        or failure == "capacity"
    )
    assert client.execution_calls == 0


@pytest.mark.asyncio
async def test_scope_helpers_and_registration(monkeypatch: pytest.MonkeyPatch) -> None:
    hass, _support, _policy = _api_harness(monkeypatch)
    typed_hass = cast(HomeAssistant, hass)
    entry = hass.config_entries.async_get_entry("entry-a")
    assert hil_write._entry_scope(typed_hass, "entry-a") is not None
    assert hil_write._entry_scope(typed_hass, "missing") is None
    entry.domain = "other"
    assert hil_write._entry_scope(typed_hass, "entry-a") is None
    entry.domain = "allpowers_ble"
    entry.state = ConfigEntryState.NOT_LOADED
    assert hil_write._entry_scope(typed_hass, "entry-a") is None
    entry.state = ConfigEntryState.LOADED
    entry.runtime_data = None
    assert hil_write._entry_scope(typed_hass, "entry-a") is None
    assert hil_write.data_conflicted(SimpleNamespace(identity_conflicted=True))
    assert hil_write.data_conflicted(SimpleNamespace())
    assert not hil_write.data_conflicted(SimpleNamespace(identity_conflicted=False))
    connection = _Connection(admin=False)
    assert not hil_write._admin(connection, {"id": 8})
    assert connection.errors[-1][1] == "unauthorized"
    registered = []
    monkeypatch.setattr(
        hil_write.websocket_api,
        "async_register_command",
        lambda _hass, handler: registered.append(handler),
    )
    await hil_write.async_register(typed_hass)
    assert registered == [
        hil_write.ws_write_authorize,
        hil_write.ws_write_execute,
        hil_write.ws_write_revoke,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        "non_admin",
        "bad_scope",
        "not_ready",
        "stale_generation",
        "missing_grant",
        "wrong_connection",
        "candidate_missing",
        "wrong_presence",
        "wrong_gatt",
        "catalog_ineligible",
        "executor_error",
        "executor_timeout",
        "executor_value_error",
        "no_route",
    ],
)
async def test_execute_denials_and_inconclusive_results(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hass, _support, policy = _api_harness(monkeypatch)
    typed_hass = cast(HomeAssistant, hass)
    entry = hass.config_entries.async_get_entry("entry-a")
    client = entry.runtime_data.client
    connection = _Connection(admin=failure != "non_admin")
    token = "A" * 43
    if failure not in {
        "non_admin",
        "bad_scope",
        "not_ready",
        "stale_generation",
        "missing_grant",
    }:
        scope_connection = (
            hil_write._connection_session(typed_hass, connection, create=True)
            if failure != "wrong_connection"
            else "different-session"
        )
        assert scope_connection is not None
        hil_write.store(typed_hass).issue(
            connection_id=scope_connection,
            user_id=connection.user.id,
            entry_id="entry-a",
            identity="SYNTHETIC",
            hardware="9.1",
            firmware="test-fw",
            generation=5,
            feature="dc_output",
            target=True,
        )
        token = next(iter(hil_write.store(typed_hass).grants))
    if failure == "bad_scope":
        msg_entry = "bad/id"
    else:
        msg_entry = "entry-a"
    if failure == "not_ready":
        hass.config_entries.async_get_entry = lambda _entry_id: None
    elif failure == "stale_generation":
        client.active_session_generation = None
    elif failure == "candidate_missing":
        monkeypatch.setattr(hil_write, "CANDIDATE_POLICIES", {})
    elif failure == "wrong_presence":
        monkeypatch.setattr(
            hil_write,
            "CANDIDATE_POLICIES",
            {
                ("SYNTHETIC", "9.1", "test-fw", ModelFeature.DC_OUTPUT): replace(
                    policy, physical_presence=PhysicalPresence.UNKNOWN
                )
            },
        )
    elif failure == "wrong_gatt":
        monkeypatch.setattr(
            hil_write,
            "CANDIDATE_POLICIES",
            {
                ("SYNTHETIC", "9.1", "test-fw", ModelFeature.DC_OUTPUT): replace(
                    policy, gatt_contract=("wrong", "wrong", "wrong")
                )
            },
        )
    elif failure == "catalog_ineligible":
        monkeypatch.setattr(
            hil_write,
            "model_feature_capability",
            lambda _support, _feature: SimpleNamespace(
                hil_candidate_eligible=False,
                physical_presence=PhysicalPresence.PRESENT,
            ),
        )
    elif failure in {"executor_error", "executor_timeout", "executor_value_error"}:
        error = {
            "executor_error": hil_write.AllpowersClientError("denied"),
            "executor_timeout": TimeoutError("late"),
            "executor_value_error": ValueError("invalid"),
        }[failure]

        async def fail_execute(*_args: Any, **_kwargs: Any) -> None:
            raise error

        client.async_hil_set_output = fail_execute
    elif failure == "no_route":
        client._connected_route = None

        async def reject_unrouted_execute(*_args: Any, **_kwargs: Any) -> None:
            raise hil_write.StateUnavailableError("route unavailable")

        client.async_hil_set_output = reject_unrouted_execute

    await cast(Any, hil_write.ws_write_execute)(
        cast(Any, hass),
        cast(Any, connection),
        {"id": 21, "entry_id": msg_entry, "token": token},
    )
    if failure in {
        "executor_error",
        "executor_timeout",
        "executor_value_error",
        "no_route",
    }:
        assert connection.results[-1][1]["outcome"] == "inconclusive"
    else:
        assert connection.errors
    assert client.execution_calls == 0


@pytest.mark.asyncio
async def test_revoke_rejects_non_admin_and_malformed_token() -> None:
    hass = _FakeHass()
    connection = _Connection(admin=False)
    await cast(Any, hil_write.ws_write_revoke)(
        cast(Any, hass), cast(Any, connection), {"id": 1, "token": "x" * 43}
    )
    assert connection.errors[-1][1] == "unauthorized"
    connection = _Connection()
    await cast(Any, hil_write.ws_write_revoke)(
        cast(Any, hass), cast(Any, connection), {"id": 2, "token": "short"}
    )
    assert connection.errors[-1][1] == "invalid_scope"


def test_entry_scope_rejects_missing_model_and_hardware(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hass, _support, _policy = _api_harness(monkeypatch)
    typed_hass = cast(HomeAssistant, hass)
    coordinator = hass.config_entries.async_get_entry(
        "entry-a"
    ).runtime_data.coordinator
    monkeypatch.setattr(
        hil_write,
        "runtime_model_support",
        lambda _coordinator: SimpleNamespace(model=None, profile="synthetic-v1"),
    )
    assert hil_write._entry_scope(typed_hass, "entry-a") is None
    monkeypatch.setattr(
        hil_write,
        "runtime_model_support",
        lambda _coordinator: SimpleNamespace(model="SYNTHETIC", profile="synthetic-v1"),
    )
    coordinator.data.session_hardware_version = None
    coordinator.data.settings = None
    assert hil_write._entry_scope(typed_hass, "entry-a") is None
