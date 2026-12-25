"""Config-flow regressions for entry changes during an active scan."""

from __future__ import annotations

from typing import Any, cast

import pytest
from homeassistant.const import CONF_ADDRESS

from custom_components.allpowers_ble import config_flow
from custom_components.allpowers_ble.const import (
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_REGISTRY_ID,
    CONF_REPLACE_DEVICE,
)
from tests._config_flow.support import _config_entry, new_reconfigure_flow
from tests.ha_stubs import ConfigEntry as StubConfigEntry
from tests.helpers import ADDRESS, FakeHass


@pytest.mark.asyncio
@pytest.mark.parametrize("interleaving", ["changed", "removed"])
async def test_reconfigure_aborts_if_entry_changes_during_active_scan(
    monkeypatch: pytest.MonkeyPatch,
    interleaving: str,
) -> None:
    """The scan boundary rejects updates before candidate probes can start."""
    updated_address = "22:33:44:55:66:77"
    entry = _config_entry(
        title="Original station",
        data={CONF_ADDRESS: ADDRESS, "device_name": "Original station"},
        unique_id=ADDRESS,
    )
    flow = new_reconfigure_flow(entry)
    fake_entries = cast(FakeHass, flow.hass).config_entries
    probes: list[str] = []

    async def request_scan(_hass: Any) -> None:
        if interleaving == "changed":
            flow.hass.config_entries.async_update_entry(
                entry,
                data={
                    **entry.data,
                    CONF_ADDRESS: updated_address,
                    CONF_REGISTRY_ID: "pending-target",
                    CONF_PREVIOUS_REGISTRY_ID: "stable-source",
                    CONF_REPLACE_DEVICE: True,
                },
                title="Updated station",
                unique_id=updated_address,
            )
        else:
            fake_entries.entries.remove(cast(StubConfigEntry[Any], entry))

    async def probe(_hass: Any, **kwargs: Any) -> None:
        probes.append(kwargs["address"])

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth, "async_discovered_service_info", lambda *a, **k: []
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_reconfigure(
        {CONF_ADDRESS: ADDRESS, "device_name": "Submitted stale name"}
    )

    assert result == {
        "type": "abort",
        "reason": (
            "reconfigure_changed"
            if interleaving == "changed"
            else "reconfigure_entry_removed"
        ),
    }
    assert probes == []
    assert fake_entries.scheduled_reloads == []
    if interleaving == "changed":
        assert entry.data[CONF_ADDRESS] == updated_address
        assert entry.data[CONF_PREVIOUS_REGISTRY_ID] == "stable-source"
        assert entry.unique_id == updated_address
        assert entry.title == "Updated station"
    else:
        assert entry not in fake_entries.async_entries()
