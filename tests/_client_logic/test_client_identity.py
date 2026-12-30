"""Model identity persistence decisions without importing Home Assistant."""

from __future__ import annotations

import builtins
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest


def load_identity_module(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    package_dir = Path(__file__).parents[2] / "custom_components" / "allpowers_ble"
    package_name = "isolated_client_identity_package"
    package = ModuleType(package_name)
    package.__path__ = [str(package_dir)]
    sys.modules[package_name] = package
    original_import = builtins.__import__

    def reject_home_assistant(
        name: str,
        global_namespace: dict[str, object] | None = None,
        local_namespace: dict[str, object] | None = None,
        fromlist: tuple[str, ...] | list[str] = (),
        level: int = 0,
    ) -> ModuleType:
        if name == "homeassistant" or name.startswith("homeassistant."):
            raise AssertionError(f"unexpected Home Assistant import: {name}")
        return original_import(name, global_namespace, local_namespace, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", reject_home_assistant)
    try:
        return import_module(f"{package_name}.device_client.decisions.identity")
    finally:
        for name in tuple(sys.modules):
            if name == package_name or name.startswith(f"{package_name}."):
                sys.modules.pop(name, None)


@pytest.mark.parametrize(
    ("changes", "expected_action", "expected_identity"),
    [
        pytest.param(
            {"settings_fresh": False},
            "NONE",
            None,
            id="stale-settings-do-not-authorize-persistence",
        ),
        pytest.param(
            {
                "current_identity": "S700 V2.0",
                "pending_identity": "S700 V2.0",
                "settings_fresh": False,
                "passive_evidence": True,
            },
            "ADOPT_PENDING",
            "S700 V2.0",
            id="compatible-passive-status-can-confirm-identity",
        ),
        pytest.param(
            {"pending_generation": 2},
            "NONE",
            None,
            id="candidate-from-an-old-generation-is-ignored",
        ),
        pytest.param(
            {},
            "ADOPT_PENDING",
            "R600",
            id="current-supported-identity-can-clear-conflict",
        ),
        pytest.param(
            {"hardware_version": "0.3", "raw_hardware_version": 0x03},
            "ADOPT_PENDING",
            "R600",
            id="verified-current-identity-can-clear-conflict",
        ),
        pytest.param(
            {
                "current_identity": "AP S500",
                "pending_identity": "AP S500",
            },
            "NONE",
            None,
            id="current-unsupported-identity-stays-conflicted",
        ),
        pytest.param(
            {
                "current_identity": "",
            },
            "ADOPT_PENDING",
            "R600",
            id="empty-identity-can-adopt-supported-candidate",
        ),
        pytest.param(
            {
                "current_identity": "",
                "pending_identity": "AP S500",
            },
            "NONE",
            None,
            id="empty-identity-rejects-unsupported-candidate",
        ),
        pytest.param(
            {
                "pending_identity": "VOLIX P1800",
                "hardware_version": "0.3",
                "raw_hardware_version": 0x03,
            },
            "NONE",
            None,
            id="different-candidate-never-replaces-stored-identity",
        ),
        pytest.param(
            {"pending_generation": None},
            "ADOPT_PENDING",
            "R600",
            id="generationless-pending-candidate-retains-existing-policy",
        ),
        pytest.param(
            {"pending_generation": None, "active_generation": None},
            "NONE",
            None,
            id="generationless-candidate-needs-an-active-session",
        ),
        pytest.param(
            {"pending_generation": 7, "active_generation": None},
            "NONE",
            None,
            id="ended-session-candidate-needs-an-active-session",
        ),
        pytest.param(
            {
                "pending_identity": None,
                "pending_generation": None,
            },
            "PERSIST_CURRENT",
            "R600",
            id="specific-current-identity-is-persisted-without-candidate",
        ),
        pytest.param(
            {
                "current_identity": "S700 V2.0",
                "pending_identity": None,
                "pending_generation": None,
                "passive_evidence": True,
            },
            "PERSIST_CURRENT",
            "S700 V2.0",
            id="canonical-s700-identity-is-persisted-after-reload",
        ),
        pytest.param(
            {
                "current_identity": "ALLPOWERS power station",
                "pending_identity": None,
                "pending_generation": None,
            },
            "NONE",
            None,
            id="generic-current-identity-is-not-persisted",
        ),
    ],
)
def test_model_identity_persistence_decision(
    changes: dict[str, object],
    expected_action: str,
    expected_identity: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_identity_module(monkeypatch)
    arguments: dict[str, object] = {
        "current_identity": "R600",
        "pending_identity": "R600",
        "pending_generation": 3,
        "active_generation": 3,
        "settings_fresh": True,
        "hardware_version": None,
        "raw_hardware_version": None,
    }
    arguments.update(changes)

    decision = module.decide_model_identity_persistence(**arguments)

    assert decision.action is getattr(
        module.ModelIdentityPersistenceAction, expected_action
    )
    assert decision.identity == expected_identity


def test_module_imports_without_home_assistant_or_package_import_barrier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_identity_module(monkeypatch)

    assert module.ModelIdentityPersistenceAction.NONE.name == "NONE"
