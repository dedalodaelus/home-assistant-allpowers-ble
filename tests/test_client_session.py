"""Session identity and freshness decisions without Home Assistant imports."""

from __future__ import annotations

import builtins
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


def load_session_module(monkeypatch: pytest.MonkeyPatch) -> object:
    """Load the pure module without executing the integration package initializer."""
    source = (
        Path(__file__).parents[1]
        / "custom_components"
        / "allpowers_ble"
        / "device_client"
        / "decisions"
        / "session.py"
    )
    module_name = "isolated_client_session"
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
    ("active_generation", "expected_generation", "same_client", "expected"),
    [
        (4, 4, True, True),
        (5, 4, True, False),
        (4, 4, False, False),
        (None, 4, True, False),
    ],
)
def test_session_match_requires_current_generation_and_client(
    active_generation: int | None,
    expected_generation: int,
    same_client: bool,
    expected: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_session_module(monkeypatch)
    current_client = object()
    expected_client = current_client if same_client else object()
    client = SimpleNamespace(
        active_session_generation=active_generation,
        _client=current_client,
    )

    assert (
        module.session_matches(client, expected_generation, expected_client) is expected
    )


def test_telemetry_freshness_includes_boundary_and_rejects_missing_or_old_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_session_module(monkeypatch)

    assert module.telemetry_is_fresh(90.0, now=100.0, stale_timeout=10.0)
    assert not module.telemetry_is_fresh(89.9, now=100.0, stale_timeout=10.0)
    assert not module.telemetry_is_fresh(None, now=100.0, stale_timeout=10.0)


def test_freshness_state_requires_connection_and_tracks_each_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_session_module(monkeypatch)

    assert module.freshness_state(
        connected=True,
        status_monotonic=90.0,
        settings_monotonic=80.0,
        now=100.0,
        stale_timeout=10.0,
        settings_stale_timeout=20.0,
    ) == (True, True)
    assert module.freshness_state(
        connected=True,
        status_monotonic=89.9,
        settings_monotonic=None,
        now=100.0,
        stale_timeout=10.0,
        settings_stale_timeout=20.0,
    ) == (False, False)
    assert module.freshness_state(
        connected=True,
        status_monotonic=100.0,
        settings_monotonic=79.0,
        now=100.0,
        stale_timeout=10.0,
        settings_stale_timeout=20.0,
    ) == (True, False)
    assert module.freshness_state(
        connected=True,
        status_monotonic=89.0,
        settings_monotonic=100.0,
        now=100.0,
        stale_timeout=10.0,
        settings_stale_timeout=20.0,
    ) == (False, True)
    assert module.freshness_state(
        connected=False,
        status_monotonic=100.0,
        settings_monotonic=100.0,
        now=100.0,
        stale_timeout=10.0,
        settings_stale_timeout=20.0,
    ) == (False, False)
