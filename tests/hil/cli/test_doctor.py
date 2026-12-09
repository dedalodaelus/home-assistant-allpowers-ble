"""Readiness and doctor command behavior contracts."""

from __future__ import annotations
import json
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.hil import cli, discovery, environment
from tests.hil.support.cli_fixtures import FakeHA, RegistryData, make_args


def test_read_only_snapshot_excludes_rest_attributes_and_arbitrary_states(
    allpowers_registry: RegistryData,
) -> None:
    fake = FakeHA(allpowers_registry)
    chosen = discovery.find_devices(*allpowers_registry)[0]
    sample = environment.read_only_sample(cast(Any, fake), chosen)
    assert sample["battery"]["value"] == 76
    assert sample["firmware_version"]["value"] == "0.2"
    assert "secret" not in json.dumps(sample)
    assert sample["output_power"]["value"] is None
    assert environment.safe_state_value("battery", "my secret") is None
    assert environment.safe_state_value("connected", "another") is None


def test_doctor_performs_read_only_checks_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "SECRET_BEARER_TOKEN")
    args = make_args(
        "doctor",
        "--ha-url",
        "https://example.test",
        "--non-interactive",
        "--output-root",
        str(tmp_path / "no-results"),
    )
    assert cli.execute(args) == 0
    captured = capsys.readouterr().out
    assert "ALLPOWERS devices: 1" in captured
    assert "SECRET_BEARER_TOKEN" not in captured
    assert "secret-device-id" not in captured
    assert not (tmp_path / "no-results").exists()
    assert all(call[0] in {"get", "ws"} for call in fake.calls)


def test_doctor_prints_verified_installed_commit(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
) -> None:
    fingerprint = "a" * 64
    commit = "b" * 40
    fake = FakeHA(allpowers_registry)
    cast(Any, fake).integration_build_fingerprint = lambda: fingerprint
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(
        environment, "_local_integration_snapshot", lambda: (fingerprint, [])
    )
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: True)
    monkeypatch.setattr(
        environment,
        "local_commit",
        lambda: environment.observed(commit, "runner_git_checkout"),
    )
    monkeypatch.setenv("HA_HIL_TOKEN", "test-token")

    assert (
        cli.main(["doctor", "--ha-url", "https://example.test", "--non-interactive"])
        == 0
    )
    output = capsys.readouterr().out
    assert "Installed integration build: verified" in output
    assert f"Installed integration commit: {commit}" in output


@pytest.mark.parametrize(
    ("state", "expected_exit"),
    [
        ("loaded", 0),
        ("not_loaded", 2),
        ("setup_error", 2),
        ("setup_retry", 2),
        ("migration_error", 2),
        ("setup_in_progress", 2),
        ("unload_in_progress", 2),
        ("future_unknown_state", 2),
        (None, 2),
    ],
)
def test_doctor_reports_actual_config_entry_readiness(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
    state: str | None,
    expected_exit: int,
) -> None:
    """A stale device-registry row cannot qualify as a running integration."""
    fake = FakeHA(allpowers_registry)
    fake.entries[0]["state"] = state
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "SECRET_VALUE")
    assert (
        cli.main(["doctor", "--ha-url", "https://example.test", "--non-interactive"])
        == expected_exit
    )
    output = capsys.readouterr().out
    if state in discovery.CONFIG_ENTRY_STATES:
        assert state in output
    else:
        assert "unverified" in output
    assert "SECRET_VALUE" not in output
    assert "secret-entry-1" not in output
    if expected_exit:
        assert "Preflight inconclusive or incomplete" in output
    else:
        assert "Preflight ready" in output


def test_doctor_missing_entry_permissions_remains_unknown_but_run_is_available(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
) -> None:
    """Missing optional entry data must not block a read-only snapshot."""
    entities, devices, _ = allpowers_registry
    fake = FakeHA(cast(Any, (entities, devices, None)))
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "SECRET_VALUE")
    args = ["--ha-url", "https://example.test", "--non-interactive"]
    assert cli.main(["doctor", *args]) == 2
    assert cli.main(["run", *args, "--output-root", str(tmp_path)]) == 0
    sessions = list(tmp_path.glob("*/private/session.json"))
    assert len(sessions) == 1
    state = json.loads(sessions[0].read_text())["device"]["integration_entry_state"]
    assert state["value"] is None
    assert state["verified"] is False
    assert "SECRET_VALUE" not in capsys.readouterr().out


def test_doctor_detects_disabled_entries(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
) -> None:
    fake = FakeHA(allpowers_registry)
    fake.entries[0]["disabled_by"] = "user"
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "SECRET_VALUE")
    assert cli.main(["doctor", "--ha-url", "https://example.test"]) == 2
    output = capsys.readouterr().out
    assert "integration disabled" in output
    assert "SECRET_VALUE" not in output


@pytest.mark.parametrize(
    ("connected", "telemetry", "expected"),
    [
        ("on", "on", "ready"),
        ("off", "on", "incomplete"),
        ("on", "off", "incomplete"),
        ("unknown", "on", "inconclusive"),
        ("on", "unknown", "inconclusive"),
        ("unavailable", "unavailable", "inconclusive"),
    ],
)
def test_doctor_checks_connection_and_telemetry_independently(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
    connected: str,
    telemetry: str,
    expected: str,
) -> None:
    fake = FakeHA(allpowers_registry)
    fake.state_overrides = {
        "binary_sensor.my_name_connected": connected,
        "binary_sensor.my_name_telemetry_available": telemetry,
    }
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "DUMMY_TEST_TOKEN")
    result = cli.main(
        ["doctor", "--ha-url", "https://example.test", "--non-interactive"]
    )
    assert result == (0 if expected == "ready" else 2)
    output = capsys.readouterr().out
    assert f"overall={expected}" in output
    assert "DUMMY_TEST_TOKEN" not in output
    assert "HIL qualification" in output or "no HIL qualification" in output


def test_disabled_telemetry_sensor_is_unknown_not_hardware_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
) -> None:
    entities, devices, entries = allpowers_registry
    for entity in entities:
        if entity.get("entity_id") == "binary_sensor.my_name_telemetry_available":
            entity["disabled_by"] = "integration"
    fake = FakeHA((entities, devices, entries))
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "DUMMY_TEST_TOKEN")
    assert (
        cli.main(["doctor", "--ha-url", "https://example.test", "--non-interactive"])
        == 2
    )
    output = capsys.readouterr().out
    assert "BLE=ready" in output
    assert "telemetry=unknown" in output
    assert "overall=inconclusive" in output
    assert "disabled by default" in output
