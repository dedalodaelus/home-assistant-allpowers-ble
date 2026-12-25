"""Manifest Bluetooth rules follow Home Assistant's pinned matcher semantics."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from homeassistant.components.bluetooth.match import ble_device_matches
import pytest

from custom_components.allpowers_ble import config_flow
from custom_components.allpowers_ble.device_client.model_support import (
    canonical_model_identity,
)

pytestmark = pytest.mark.homeassistant

MANIFEST = Path(__file__).parents[2] / "custom_components/allpowers_ble/manifest.json"
FFF0 = "0000fff0-0000-1000-8000-00805f9b34fb"


def _advertisement(
    *,
    name: str | None = None,
    service_uuids: tuple[str, ...] = (),
    connectable: bool = True,
) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        service_uuids=service_uuids,
        service_data={},
        manufacturer_data={},
        connectable=connectable,
    )


def _matches(matcher: Any, advertisement: Any) -> bool:
    """Run HA's typed matcher against the minimal attributes it reads."""
    return ble_device_matches(matcher, advertisement)


def _manual_matches(advertisement: Any) -> bool:
    """Run the production config-flow predicate on a minimal advertisement."""
    return config_flow._matches_device(advertisement)


def test_manifest_rules_match_home_assistant_ble_matcher() -> None:
    """HA matches provided names and UUIDs directly, including their case.

    Manual config-flow discovery uppercases names and lowercases service UUIDs.
    The pinned Home Assistant manifest matcher uses fnmatch on the supplied
    name and exact service UUID membership. Preserve both paths' existing case
    behavior.
    """
    rules: list[dict[str, Any]] = json.loads(MANIFEST.read_text(encoding="utf-8"))[
        "bluetooth"
    ]
    name_rules = [rule for rule in rules if "local_name" in rule]
    service_rule = next(rule for rule in rules if "service_uuid" in rule)
    assert canonical_model_identity("ap r1500 lite") == "AP R1500 LITE"

    for prefix, name in (
        ("VOLIX P1800*", "VOLIX P1800 HW 0.3"),
        ("R600*", "R600 V2.0"),
        ("AP R*", "AP R1500 LITE"),
        ("AP S*", "AP S500"),
        ("ALLPOWERS*", "ALLPOWERS R600"),
    ):
        rule = next(rule for rule in name_rules if rule["local_name"] == prefix)
        positive = _advertisement(name=name)
        assert _matches(rule, positive)
        assert _manual_matches(positive)
        assert not _matches(
            rule, _advertisement(name=name.lower())
        )  # Home Assistant name matching is case-sensitive.
        assert _manual_matches(_advertisement(name=name.lower()))
        negative = _advertisement(name=f"NOT {name}")
        assert not _matches(rule, negative)
        assert not _manual_matches(negative)

    s_family_rule = next(rule for rule in name_rules if rule["local_name"] == "AP S*")
    for name in ("AP S300", "AP S300 V2.0", "AP S300 V3.0"):
        advertisement = _advertisement(name=name)
        assert _matches(s_family_rule, advertisement)
        assert _manual_matches(advertisement)
        assert not _matches(s_family_rule, _advertisement(name=f"NOT {name}"))

    service_only = _advertisement(service_uuids=(FFF0,))
    assert _matches(service_rule, service_only)
    assert _manual_matches(service_only)
    unrelated_uuid = _advertisement(
        service_uuids=("0000180f-0000-1000-8000-00805f9b34fb",)
    )
    assert not _matches(service_rule, unrelated_uuid)
    assert not _manual_matches(unrelated_uuid)
    uppercase_uuid = _advertisement(service_uuids=(FFF0.upper(),))
    assert not _matches(service_rule, uppercase_uuid)
    assert _manual_matches(uppercase_uuid)  # Manual discovery lowercases UUIDs.
    assert not any(
        _matches(rule, _advertisement(name="Unrelated power station")) for rule in rules
    )
    assert not any(
        _matches(rule, _advertisement(name="R600 V2.0", connectable=False))
        for rule in rules
    )
