"""Supported Home Assistant version checks for the live HIL preflight."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.hil import cli, ha_version
from scripts.hil.api import HAAPIError
from tests.hil.support.cli_fixtures import FakeHA, RegistryData


def set_minimum(monkeypatch: pytest.MonkeyPatch, path: Path, value: str) -> None:
    path.write_text(json.dumps({"homeassistant": value}), encoding="utf-8")
    monkeypatch.setattr(ha_version, "HACS_CONFIG", path)


@pytest.mark.parametrize(
    "detected",
    [
        "2026.11.3",
        "2026.11.4",
        "2026.11.10",
        "2026.12.0",
        "2027.1.0",
        "2026.12.0b1",
        "2026.12.0.dev202611200230",
    ],
)
def test_accepts_minimum_and_later_versions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, detected: str
) -> None:
    set_minimum(monkeypatch, tmp_path / "hacs.json", "2026.11.3")
    ha_version.check_ha_version(detected)


@pytest.mark.parametrize(
    "detected",
    [
        "2026.11.2",
        "2026.10.4",
        "2026.8.0",
        "2025.12.9",
        "2026.11.3b1",
        "2026.11.3.dev0",
    ],
)
def test_rejects_versions_below_minimum(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, detected: str
) -> None:
    set_minimum(monkeypatch, tmp_path / "hacs.json", "2026.11.3")
    with pytest.raises(HAAPIError) as error:
        ha_version.check_ha_version(detected)
    assert detected in str(error.value)
    assert "2026.11.3" in str(error.value)


@pytest.mark.parametrize(
    "detected",
    [
        None,
        "20261103",
        "",
        "untrusted",
        "2026.11",
        "2026.11.3.192.168.1.25",
        "2026.11.3\n",
    ],
)
def test_rejects_malformed_versions_without_echoing_untrusted_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, detected: Any
) -> None:
    set_minimum(monkeypatch, tmp_path / "hacs.json", "2026.11.3")
    with pytest.raises(HAAPIError) as error:
        ha_version.check_ha_version(detected)
    assert "2026.11.3" in str(error.value)
    if detected in {"untrusted", "2026.11.3.192.168.1.25"}:
        assert detected not in str(error.value)


def test_minimum_tracks_hacs_json_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "hacs.json"
    set_minimum(monkeypatch, path, "2026.11.3")
    ha_version.check_ha_version("2026.11.3")
    set_minimum(monkeypatch, path, "2026.12.1")
    with pytest.raises(HAAPIError) as error:
        ha_version.check_ha_version("2026.11.3")
    assert "2026.11.3" in str(error.value)
    assert "2026.12.1" in str(error.value)


@pytest.mark.parametrize(
    "contents",
    [None, "not json", "[]", "{}", "null", '{"homeassistant":"2026.11"}'],
)
def test_invalid_hacs_json_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, contents: str | None
) -> None:
    path = tmp_path / "hacs.json"
    if contents is not None:
        path.write_text(contents, encoding="utf-8")
    monkeypatch.setattr(ha_version, "HACS_CONFIG", path)
    with pytest.raises(HAAPIError, match="hacs.json"):
        ha_version.minimum_ha_version()


@pytest.mark.parametrize("command", ["doctor", "onboard"])
def test_cli_rejects_unsupported_version_before_discovery(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    allpowers_registry: RegistryData,
    command: str,
) -> None:
    set_minimum(monkeypatch, tmp_path / "hacs.json", "2026.12.1")

    class OldHA(FakeHA):
        discovery_called = False

        def config(self) -> dict[str, str | float]:
            return {"version": "2026.11.3"}

        def discovery(
            self,
        ) -> tuple[
            list[dict[str, Any]],
            list[dict[str, Any]],
            dict[str, str],
            list[dict[str, Any]],
        ]:
            self.discovery_called = True
            return super().discovery()

    fake = OldHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "interaction_available", lambda: True)
    monkeypatch.setenv("HA_HIL_TOKEN", "test-token")
    output = tmp_path / "no-results"
    args = [command, "--ha-url", "https://example.test", "--output-root", str(output)]
    if command == "doctor":
        args.append("--non-interactive")
    assert cli.main(args) == 2
    captured = capsys.readouterr()
    assert "2026.11.3" in captured.err
    assert "2026.12.1" in captured.err
    assert not fake.discovery_called
    assert not output.exists()
