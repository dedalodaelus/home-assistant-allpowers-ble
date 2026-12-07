"""Pure maintenance deadline decisions without Home Assistant imports."""

from __future__ import annotations

import builtins
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys

import pytest


def load_maintenance_module(monkeypatch: pytest.MonkeyPatch) -> object:
    source = (
        Path(__file__).parents[1]
        / "custom_components"
        / "allpowers_ble"
        / "device_client"
        / "decisions"
        / "maintenance.py"
    )
    module_name = "isolated_client_maintenance"
    spec = spec_from_file_location(module_name, source)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    original_import = builtins.__import__

    def reject_home_assistant(name: str, *args: object, **kwargs: object) -> object:
        if name == "homeassistant" or name.startswith("homeassistant."):
            raise AssertionError(f"unexpected Home Assistant import: {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_home_assistant)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(module_name, None)
    return module


@pytest.mark.parametrize(
    ("now", "packet", "status", "connected", "expected"),
    [
        (151.0, 100.0, 120.0, 90.0, "TRANSPORT"),
        (151.0, 150.0, 100.0, 90.0, "TELEMETRY"),
        (151.0, 100.0, 100.0, 90.0, "TRANSPORT"),
        (151.0, 101.0, 101.0, 90.0, None),
        (151.0, None, None, None, None),
        (151.0, None, 150.0, 100.0, "TRANSPORT"),
        (151.0, 150.0, None, 100.0, "TELEMETRY"),
    ],
)
def test_watchdog_classification_preserves_precedence_and_deadline(
    now: float,
    packet: float | None,
    status: float | None,
    connected: float | None,
    expected: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_maintenance_module(monkeypatch)

    result = module.expired_watchdog_kind(
        now=now,
        watchdog_timeout=50.0,
        last_packet_monotonic=packet,
        status_monotonic=status,
        connected_monotonic=connected,
    )

    assert result is (
        None if expected is None else getattr(module.WatchdogKind, expected)
    )


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"session_current": False}, "NONE"),
        ({"keepalive_capable": False}, "NONE"),
        ({}, "RECONNECT"),
        pytest.param(
            {"keepalive_capable": False, "authorization_pending": True},
            "REQUEST_STATUS",
            id="authorization-pending-without-confirmation-polls",
        ),
        pytest.param(
            {
                "keepalive_capable": False,
                "authorization_pending": True,
                "has_pending_settings_transaction": True,
            },
            "RECONNECT",
            id="pending-confirmation-forces-renewal",
        ),
        pytest.param(
            {
                "keepalive_capable": False,
                "authorization_pending": True,
                "settings_confirmation_blocked": True,
            },
            "RECONNECT",
            id="blocked-confirmation-forces-renewal",
        ),
        (
            {
                "keepalive_capable": False,
                "authorization_pending": True,
                "now": 280.0,
            },
            "REQUEST_STATUS",
        ),
        (
            {
                "keepalive_capable": False,
                "authorization_pending": True,
                "now": 280.001,
            },
            "RECONNECT",
        ),
        (
            {
                "keepalive_capable": False,
                "authorization_pending": True,
                "has_settings": False,
            },
            "RECONNECT",
        ),
        (
            {
                "keepalive_capable": False,
                "authorization_pending": True,
                "now": 159.999,
                "settings_monotonic": 1.0,
                "settings_stale_timeout": 10.0,
            },
            "REQUEST_STATUS",
        ),
        (
            {
                "last_keepalive_monotonic": None,
                "settings_monotonic": 100.0,
                "connected_monotonic": 120.0,
            },
            "RECONNECT",
        ),
        pytest.param(
            {
                "keepalive_capable": False,
                "authorization_pending": True,
                "settings_monotonic": None,
            },
            "RECONNECT",
            id="missing-settings-timestamp-reconnects",
        ),
        pytest.param(
            {
                "keepalive_capable": False,
                "authorization_pending": True,
                "last_keepalive_monotonic": None,
                "settings_monotonic": None,
            },
            "RECONNECT",
            id="connected-timestamp-is-final-fallback",
        ),
        (
            {
                "last_keepalive_monotonic": 120.0,
                "settings_monotonic": 100.0,
                "connected_monotonic": 90.0,
            },
            "REQUEST_STATUS",
        ),
        (
            {
                "last_keepalive_monotonic": None,
                "settings_monotonic": None,
                "connected_monotonic": None,
            },
            "REQUEST_STATUS",
        ),
        (
            {
                "now": 160.0,
                "last_keepalive_monotonic": 0.0,
                "keepalive_interval": 120.0,
            },
            "REQUEST_STATUS",
        ),
    ],
)
def test_keepalive_recovery_decision_selects_session_action(
    changes: dict[str, object],
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_maintenance_module(monkeypatch)
    arguments: dict[str, object] = {
        "session_current": True,
        "keepalive_capable": True,
        "authorization_pending": False,
        "now": 160.0,
        "last_keepalive_monotonic": 100.0,
        "settings_monotonic": 100.0,
        "connected_monotonic": 100.0,
        "keepalive_interval": 60.0,
        "has_settings": True,
        "settings_stale_timeout": 180.0,
        "has_pending_settings_transaction": False,
        "settings_confirmation_blocked": False,
    }
    arguments.update(changes)

    result = module.settings_keepalive_recovery_action(**arguments)

    assert result is getattr(module.KeepaliveRecoveryAction, expected)


@pytest.mark.parametrize(
    ("supported", "identity", "conflicted", "revision", "expected"),
    [
        (False, None, True, False, False),
        (True, None, False, False, True),
        (True, "R600", True, True, True),
        (True, "R600", False, False, True),
        (True, "VOLIX P1800", False, True, False),
        (True, "OTHER", False, False, False),
    ],
)
def test_keepalive_authorization_waits_for_current_supported_identity(
    supported: bool,
    identity: str | None,
    conflicted: bool,
    revision: bool,
    expected: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_maintenance_module(monkeypatch)

    assert (
        module.settings_keepalive_authorization_pending(
            supported=supported,
            identity=identity,
            identity_conflicted=conflicted,
            session_hardware_revision_present=revision,
        )
        is expected
    )


def test_keepalive_deadline_handles_disabled_and_unauthorized_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_maintenance_module(monkeypatch)
    common = {
        "authorization_pending": False,
        "initial_keepalive_pending": False,
        "has_settings": True,
        "settings_monotonic": 10.0,
        "now": 11.0,
        "settings_stale_timeout": 5.0,
        "last_keepalive_monotonic": 20.0,
        "connected_monotonic": 1.0,
        "keepalive_interval": 60.0,
        "retry_not_before_monotonic": None,
    }

    assert (
        module.settings_keepalive_deadline(
            **common, enabled=False, keepalive_capable=True
        )
        is None
    )
    assert (
        module.settings_keepalive_deadline(
            **common, enabled=True, keepalive_capable=False
        )
        is None
    )


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"initial_keepalive_pending": True}, 10.0),
        (
            {
                "initial_keepalive_pending": True,
                "now": 16.0,
                "last_keepalive_monotonic": None,
            },
            70.0,
        ),
        (
            {
                "initial_keepalive_pending": True,
                "retry_not_before_monotonic": 90.0,
            },
            90.0,
        ),
        (
            {
                "last_keepalive_monotonic": None,
                "settings_monotonic": None,
                "connected_monotonic": None,
            },
            None,
        ),
    ],
)
def test_keepalive_deadline_selects_initial_periodic_retry_or_none(
    changes: dict[str, object],
    expected: float | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_maintenance_module(monkeypatch)
    arguments: dict[str, object] = {
        "enabled": True,
        "keepalive_capable": True,
        "authorization_pending": False,
        "initial_keepalive_pending": False,
        "has_settings": True,
        "settings_monotonic": 10.0,
        "now": 11.0,
        "settings_stale_timeout": 5.0,
        "last_keepalive_monotonic": 20.0,
        "connected_monotonic": 1.0,
        "keepalive_interval": 60.0,
        "retry_not_before_monotonic": None,
    }
    arguments.update(changes)

    assert module.settings_keepalive_deadline(**arguments) == expected


def test_maintenance_deadline_uses_poll_when_other_times_are_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_maintenance_module(monkeypatch)

    assert (
        module.next_maintenance_deadline(
            now=100.0,
            watchdog_timeout=45.0,
            status_monotonic=None,
            last_packet_monotonic=None,
            connected_monotonic=None,
            last_status_request_monotonic=None,
            status_interval=20.0,
            keepalive_deadline=None,
            stale_timeout=15.0,
            settings_monotonic=None,
            settings_stale_timeout=90.0,
        )
        == 100.0
    )


def test_maintenance_deadline_selects_each_live_watchdog_poll_and_freshness_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_maintenance_module(monkeypatch)

    assert (
        module.next_maintenance_deadline(
            now=115.0,
            watchdog_timeout=45.0,
            status_monotonic=100.0,
            last_packet_monotonic=105.0,
            connected_monotonic=90.0,
            last_status_request_monotonic=110.0,
            status_interval=20.0,
            keepalive_deadline=140.0,
            stale_timeout=15.0,
            settings_monotonic=100.0,
            settings_stale_timeout=90.0,
        )
        == 115.0
    )


def test_expired_freshness_deadlines_are_not_reinserted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_maintenance_module(monkeypatch)

    assert (
        module.next_maintenance_deadline(
            now=116.0,
            watchdog_timeout=45.0,
            status_monotonic=100.0,
            last_packet_monotonic=105.0,
            connected_monotonic=90.0,
            last_status_request_monotonic=110.0,
            status_interval=20.0,
            keepalive_deadline=140.0,
            stale_timeout=15.0,
            settings_monotonic=100.0,
            settings_stale_timeout=15.0,
        )
        == 130.0
    )
