"""Shared fake objects and builders for HIL write grant tests."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, TypedDict

import pytest
from homeassistant.config_entries import ConfigEntryState

from custom_components.allpowers_ble.hil import write as hil_write
from custom_components.allpowers_ble.const import NOTIFY_UUID, SERVICE_UUID, WRITE_UUID
from custom_components.allpowers_ble.device_client.model_support import (
    ModelFeature,
    PhysicalPresence,
)
from custom_components.allpowers_ble.hil.write import GrantStore


class GrantScope(TypedDict):
    connection_id: str
    user_id: str
    entry_id: str
    identity: str
    hardware: str
    firmware: str | None
    generation: int
    feature: str
    target: bool | int | str


class _Connection:
    def __init__(self, *, admin: bool = True) -> None:
        self.user = SimpleNamespace(is_admin=admin, id="admin-user")
        self.errors: list[tuple[Any, ...]] = []
        self.results: list[tuple[Any, ...]] = []
        self.subscriptions: dict[Any, Any] = {}

    def send_error(self, *args: Any) -> None:
        self.errors.append(args)

    def send_result(self, *args: Any) -> None:
        self.results.append(args)


class _FakeHass:
    def __init__(
        self, runtime: Any = None, *, state: ConfigEntryState = ConfigEntryState.LOADED
    ) -> None:
        self.data: dict[str, Any] = {}
        entry = SimpleNamespace(
            entry_id="entry-a",
            domain="allpowers_ble",
            state=state,
            runtime_data=runtime,
        )
        self.config_entries = SimpleNamespace(
            async_get_entry=lambda entry_id: entry if entry_id == "entry-a" else None
        )


def _issue(store: GrantStore) -> str:
    return store.issue(
        connection_id="session-a",
        user_id="admin-user",
        entry_id="entry-a",
        identity="TEST SYNTHETIC",
        hardware="1.0",
        firmware="2.0",
        generation=4,
        feature="dc_output",
        target=True,
    ).token


def _scope() -> GrantScope:
    return {
        "connection_id": "session-a",
        "user_id": "admin-user",
        "entry_id": "entry-a",
        "identity": "TEST SYNTHETIC",
        "hardware": "1.0",
        "firmware": "2.0",
        "generation": 4,
        "feature": "dc_output",
        "target": True,
    }


def _api_harness(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_FakeHass, Any, hil_write.CandidatePolicy]:
    support = SimpleNamespace(model="SYNTHETIC", profile="synthetic-v1")

    class Client:
        active_session_generation = 5
        is_connected = True
        has_pending_transaction = False
        _connected_route = (5, SimpleNamespace(observed_route="local_adapter"))
        execution_calls = 0

        async def async_hil_set_output(
            self, feature: ModelFeature, target: bool, **kwargs: Any
        ) -> dict[str, Any]:
            self.execution_calls += 1
            return {
                "outcome": "confirmed",
                "feature": feature.value,
                "source": False,
                "target": target,
                "confirmed": True,
            }

    coordinator = SimpleNamespace(
        data=SimpleNamespace(
            session_hardware_version="9.1",
            settings=SimpleNamespace(
                hardware_version="9.1", firmware_version="test-fw"
            ),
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

    def validator(_profile: Any, _status: Any) -> bool:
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
    return hass, support, policy
