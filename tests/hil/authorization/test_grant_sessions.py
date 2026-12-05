"""Connection ownership and cleanup requirements for write grants."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.allpowers_ble import hil_write

from tests.hil.support.write_grants import _Connection, _api_harness


def test_connection_session_requires_manageable_close_subscription() -> None:
    hass = SimpleNamespace(data={})
    assert (
        hil_write._connection_session(
            hass,
            SimpleNamespace(),
            create=True,  # type: ignore[arg-type]
        )
        is None
    )
    connection = SimpleNamespace(subscriptions={})
    assert (
        hil_write._connection_session(
            hass,
            connection,
            create=False,  # type: ignore[arg-type]
        )
        is None
    )
    connection.subscriptions[hil_write._SESSION_SUBSCRIPTION_KEY] = lambda: None
    assert (
        hil_write._connection_session(
            hass,
            connection,
            create=True,  # type: ignore[arg-type]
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
    await hil_write.ws_write_authorize(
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

    await hil_write.ws_write_execute(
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
    await hil_write.ws_write_authorize(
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
    await hil_write.ws_write_execute(
        hass, connection, {"id": 2, "entry_id": "entry-a", "token": token}
    )
    assert connection.errors[-1][1] == "invalid_grant"
    assert token not in hil_write.store(hass).grants
    assert (
        hass.config_entries.async_get_entry(
            "entry-a"
        ).runtime_data.client.execution_calls
        == 0
    )
