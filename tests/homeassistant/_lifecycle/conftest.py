"""Fixtures shared by the private HA lifecycle test modules."""

from __future__ import annotations
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
import pytest
from homeassistant.const import CONF_ADDRESS
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers.frame import ReportBehavior
from homeassistant.core import HomeAssistant
from custom_components.allpowers_ble.const import (
    CONF_DEVICE_NAME,
    CONF_DEVICE_CHANGE,
    DOMAIN,
    SERVICE_UUID,
)
from tests.helpers import snapshot
from tests.homeassistant._lifecycle.support import StatefulFakeClient


@pytest.fixture(autouse=True)
def reset_stateful_client() -> None:
    StatefulFakeClient.instances.clear()
    StatefulFakeClient.default_state = snapshot()


@pytest.fixture
def strict_reload_listener_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[], None]:
    """Enable strict Core reload/listener reporting for selected lifecycle tests."""
    report_usage = config_entries.report_usage

    def enforce_strict_contract() -> None:
        def report_usage_strict(*args: Any, **kwargs: Any) -> Any:
            message = args[0] if args else kwargs.get("message", "")
            if isinstance(message, str) and "has an update listener" in message:
                kwargs["custom_integration_behavior"] = ReportBehavior.ERROR
            return report_usage(*args, **kwargs)

        monkeypatch.setattr(config_entries, "report_usage", report_usage_strict)

    return enforce_strict_contract


@pytest.fixture
def bluetooth_callbacks(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, Any]]:
    """Patch Bluetooth APIs used by setup_entry and capture passive callbacks."""

    from homeassistant.components import bluetooth

    callbacks: list[tuple[Any, Any]] = []

    monkeypatch.setattr(
        bluetooth,
        "async_ble_device_from_address",
        lambda hass, address, connectable: object(),
    )

    def register_callback(
        hass: Any, callback: Any, matcher: Any, mode: Any
    ) -> Callable[[], None]:
        del hass, mode
        callbacks.append((callback, matcher))

        def unsubscribe() -> None:
            callbacks.remove((callback, matcher))

        return unsubscribe

    monkeypatch.setattr(bluetooth, "async_register_callback", register_callback)
    return callbacks


@pytest.fixture
def reconfigure_address(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> Callable[..., Awaitable[ConfigFlowResult]]:
    import custom_components.allpowers_ble.config_flow as flow_module

    async def request_scan(_hass: HomeAssistant) -> None:
        pass

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        del kwargs

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)

    async def reconfigure(entry: Any, address: str, choice: str) -> ConfigFlowResult:
        monkeypatch.setattr(
            flow_module.bluetooth,
            "async_discovered_service_info",
            lambda hass, connectable: [
                SimpleNamespace(
                    address=address, name="ALLPOWERS R600", service_uuids=[SERVICE_UUID]
                )
            ],
        )
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_ADDRESS: address,
                CONF_DEVICE_NAME: "ALLPOWERS R600",
                CONF_DEVICE_CHANGE: choice,
            },
        )
        await hass.async_block_till_done()
        return result

    return reconfigure
