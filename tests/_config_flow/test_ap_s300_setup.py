"""AP S300 discovery uses the real bounded read-only protocol probe."""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble import config_flow
from tests._client_runtime.client_runtime_probe_support import (
    ProbeClientWithStopNotify,
    Services,
)
from tests._config_flow.support import new_flow, service_info
from tests._support.ap_s300_frames import (
    INVALID_EVIDENCE,
    STATUS_ACTIVE,
    STATUS_REQUEST,
)
from tests.ha_stubs import FakeDevice
from tests.helpers import ADDRESS


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["AP S300", "AP S300 V2.0", "AP S300 V3.0"])
async def test_s300_probe_accepts_valid_status_on_manual_and_bluetooth_paths(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    fake = ProbeClientWithStopNotify([STATUS_ACTIVE])
    _install_transport(monkeypatch, fake)
    monkeypatch.setattr(config_flow, "INITIAL_CONNECT_TIMEOUT", 0.02)
    flow = new_flow()
    await flow.async_step_bluetooth(service_info(name=name))
    result = await flow.async_step_confirm({})
    assert result["type"] == "create_entry"
    assert result["data"]["device_identity"] == name
    assert fake.writes == [STATUS_REQUEST]
    assert fake.stop_notify_calls == fake.disconnect_calls == 1

    second = ProbeClientWithStopNotify([STATUS_ACTIVE])
    _install_transport(monkeypatch, second)
    flow = new_flow()
    flow._discovered_devices = {ADDRESS: service_info(name=name)}
    result = await flow.async_step_user({"name": name, "address": ADDRESS})
    assert result["type"] == "create_entry"
    assert result["data"]["device_identity"] == name
    assert second.writes == [STATUS_REQUEST]
    assert second.stop_notify_calls == second.disconnect_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(INVALID_EVIDENCE))
async def test_s300_probe_rejects_invalid_or_ambiguous_evidence(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    fake = ProbeClientWithStopNotify([INVALID_EVIDENCE[case]])
    _install_transport(monkeypatch, fake)
    monkeypatch.setattr(config_flow, "INITIAL_CONNECT_TIMEOUT", 0.02)
    flow = new_flow()
    await flow.async_step_bluetooth(service_info(name="AP S300 V2.0"))
    result = await flow.async_step_confirm({})
    assert result["type"] == "form"
    assert result["errors"] == {"base": "timeout"}
    assert fake.writes == [STATUS_REQUEST]
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
async def test_s300_probe_ignores_bad_checksum_before_valid_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = ProbeClientWithStopNotify([INVALID_EVIDENCE["bad_checksum"], STATUS_ACTIVE])
    _install_transport(monkeypatch, fake)
    monkeypatch.setattr(config_flow, "INITIAL_CONNECT_TIMEOUT", 0.02)
    flow = new_flow()
    await flow.async_step_bluetooth(service_info(name="AP S300 V2.0"))
    result = await flow.async_step_confirm({})
    assert result["type"] == "create_entry"
    assert fake.writes == [STATUS_REQUEST]
    assert fake.stop_notify_calls == fake.disconnect_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "services", [Services(service=False), Services(characteristics=False)]
)
async def test_s300_probe_rejects_incompatible_gatt_without_write(
    monkeypatch: pytest.MonkeyPatch, services: Services
) -> None:
    fake = ProbeClientWithStopNotify([STATUS_ACTIVE])
    _install_transport(monkeypatch, fake)
    fake.services = services
    monkeypatch.setattr(config_flow, "INITIAL_CONNECT_TIMEOUT", 0.02)
    flow = new_flow()
    await flow.async_step_bluetooth(service_info(name="AP S300"))
    result = await flow.async_step_confirm({})
    assert result["type"] == "form"
    assert result["errors"] == {"base": "gatt_unavailable"}
    assert fake.writes == []
    assert fake.disconnect_calls == 1


def _install_transport(
    monkeypatch: pytest.MonkeyPatch, fake: ProbeClientWithStopNotify
) -> None:
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> ProbeClientWithStopNotify:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
