"""Shared test helpers."""

from __future__ import annotations

from collections.abc import Callable
import os
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    import probatio

    from homeassistant.components.websocket_api import const as websocket_const
    from homeassistant.helpers.typing import VolDictType

if os.environ.get("USE_REAL_HOMEASSISTANT") != "1":
    from tests.ha_stubs import install
    from tests._support.ha_action_stubs import install as install_action_stubs

    install()
    install_action_stubs()

from custom_components.allpowers_ble.protocol.codec import append_xor_checksum


@pytest.hookimpl(trylast=True)
def pytest_runtest_setup() -> None:
    """Allow Unix sockets in real-HA mode while keeping host restrictions."""
    if os.environ.get("USE_REAL_HOMEASSISTANT") != "1":
        return

    import pytest_socket

    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def pytest_configure() -> None:
    """Optionally adapt the HIL WebSocket decorator for historical HA tests."""
    if os.environ.get("ALLPOWERS_HA_2026_7_TEST_ADAPTERS") != "1":
        return

    from homeassistant.components import websocket_api
    from voluptuous.error import SchemaError

    original_websocket_command = websocket_api.websocket_command

    def compatible_websocket_command(
        schema: VolDictType | probatio.All,
    ) -> Callable[
        [websocket_const.WebSocketCommandHandler],
        websocket_const.WebSocketCommandHandler,
    ]:
        def decorate(
            func: websocket_const.WebSocketCommandHandler,
        ) -> websocket_const.WebSocketCommandHandler:
            try:
                return original_websocket_command(schema)(func)
            except SchemaError:
                vars(func)["_ws_schema"] = False
                command = _compat_schema_command(schema)
                vars(func)["_ws_command"] = command
                return func

        return decorate

    websocket_api.websocket_command = compatible_websocket_command


def _compat_schema_command(schema: VolDictType | probatio.All) -> str:
    """Read the command name from either supported WebSocket schema form."""
    if isinstance(schema, dict):
        return schema["type"]
    return schema.validators[0].schema["type"]


def build_notification(command: int, payload: bytes) -> bytes:
    """Build a checksum-valid vendor notification frame."""
    prefix = bytes((0xA5, 0x65, 0x00, 0x00, 0x00, len(payload), command))
    return append_xor_checksum(prefix + payload)


@pytest.fixture
def notification_builder() -> Callable[[int, bytes], bytes]:
    """Return a notification-frame builder."""
    return build_notification


@pytest.fixture
def status_frame(notification_builder: Callable[[int, bytes], bytes]) -> bytes:
    """Return a representative status frame."""
    return notification_builder(
        0x01,
        bytes((0x13, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )


@pytest.fixture
def settings_frame(notification_builder: Callable[[int, bytes], bytes]) -> bytes:
    """Return settings with unknown bits that writes must preserve."""
    return notification_builder(
        0x03,
        bytes((0xB5, 4, 0xAA, 0x55, 0x03, 0xAF)),
    )
