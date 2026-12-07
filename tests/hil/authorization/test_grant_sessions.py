"""Connection ownership and cleanup requirements for write grants."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble.hil import write as hil_write

from tests.hil.support.write_grants import _Connection, _FakeHass, _api_harness


def _invoke_endpoint(
    endpoint: Any, hass: Any, connection: Any, message: dict[str, Any]
) -> Awaitable[None]:
    handler = cast(
        Callable[[HomeAssistant, Any, dict[str, Any]], Awaitable[None]], endpoint
    )
    return handler(cast(HomeAssistant, hass), connection, message)


def test_connection_session_requires_manageable_close_subscription() -> None:
    hass = cast(HomeAssistant, _FakeHass())
    assert (
        hil_write._connection_session(
            hass,
            SimpleNamespace(),
            create=True,
        )
        is None
    )
    connection = SimpleNamespace(subscriptions={})
    assert (
        hil_write._connection_session(
            hass,
            connection,
            create=False,
        )
        is None
    )
    connection.subscriptions[hil_write._SESSION_SUBSCRIPTION_KEY] = lambda: None
    assert (
        hil_write._connection_session(
            hass,
            connection,
            create=True,
        )
        is None
    )


@pytest.mark.asyncio
async def test_websocket_endpoints_fail_closed_without_session_cleanup_support(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hass, _support, _policy = _api_harness(monkeypatch)
    connection = _Connection()
    del connection.subscriptions
    await _invoke_endpoint(
        hil_write.ws_write_authorize,
        hass,
        connection,
        {
            "id": 1,
            "entry_id": "entry-a",
            "feature": "dc_output",
            "target": True,
        },
    )
    assert connection.errors[-1][1] == "invalid_session"

    await _invoke_endpoint(
        hil_write.ws_write_execute,
        hass,
        connection,
        {"id": 2, "entry_id": "entry-a", "token": "A" * 43},
    )
    assert connection.errors[-1][1] == "invalid_grant"
    assert (
        hass.config_entries.async_get_entry(
            "entry-a"
        ).runtime_data.client.execution_calls
        == 0
    )


@pytest.mark.asyncio
async def test_execute_burns_grant_if_session_cleanup_record_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hass, _support, _policy = _api_harness(monkeypatch)
    connection = _Connection()
    await _invoke_endpoint(
        hil_write.ws_write_authorize,
        hass,
        connection,
        {
            "id": 1,
            "entry_id": "entry-a",
            "feature": "dc_output",
            "target": True,
        },
    )
    token = connection.results[-1][1]["token"]
    monkeypatch.setattr(hil_write, "_connection_session_cleanup", lambda _conn: None)
    await _invoke_endpoint(
        hil_write.ws_write_execute,
        hass,
        connection,
        {"id": 2, "entry_id": "entry-a", "token": token},
    )
    assert connection.errors[-1][1] == "invalid_grant"
    assert token not in hil_write.store(cast(HomeAssistant, hass)).grants
    assert (
        hass.config_entries.async_get_entry(
            "entry-a"
        ).runtime_data.client.execution_calls
        == 0
    )
