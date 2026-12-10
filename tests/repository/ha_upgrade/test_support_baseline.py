"""Offline tests for selected Home Assistant support declarations."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from scripts.repository.ha_upgrade import support_baseline as baseline
from scripts.repository.ha_upgrade import sync_ha_test_deps as sync

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "ha_test_deps"
TARGET_VERSION = "2026.12.1"


def _copy_managed_files(root: Path) -> None:
    source_root = Path(__file__).resolve().parents[3]
    for path in baseline.SUPPORT_PATHS:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((source_root / path).read_bytes())


def _install_fake_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync, "ROOT", Path.cwd())
    monkeypatch.setattr(sync, "ensure_legacy_fixture_absent", lambda: None)
    monkeypatch.setattr(sync, "installed_version", lambda _: TARGET_VERSION)
    monkeypatch.setattr(
        sync,
        "components_root_for_ha",
        lambda: FIXTURES / "new" / "components",
    )


def test_actual_sync_entrypoint_updates_all_declarations_idempotently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    _install_fake_environment(monkeypatch)
    requirements = tmp_path / "requirements_test.txt"
    requirements.write_text(
        sync.render_stack_block(
            sync.expected_stack(FIXTURES / "new" / "components", ha_version="2026.11.3")
        )
        + "\npytest>=9\n",
        encoding="utf-8",
    )
    _copy_managed_files(tmp_path)
    development = tmp_path / baseline.DEVELOPMENT_DOC
    development.write_text(
        development.read_text(encoding="utf-8")
        + "\nHistorical HA 2024.6.0 benchmark.\n",
        encoding="utf-8",
    )

    assert (
        sync.main(
            [
                "--sync",
                "--ha-version",
                TARGET_VERSION,
                "--requirements",
                str(requirements),
            ]
        )
        == 0
    )
    assert "Synchronized HA 2026.12.1" in capsys.readouterr().out

    generated = {
        path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS
    }
    assert b"homeassistant==2026.12.1" in generated["requirements_test.txt"]
    assert (
        b"pytest-homeassistant[bluetooth]==2026.12.1"
        in generated["requirements_test.txt"]
    )
    assert b"homeassistant==2026.12.1" in generated[baseline.CANDIDATE_REQUIREMENTS]
    assert json.loads(generated[baseline.HACS_CONFIG])["homeassistant"] == "2026.12.1"
    for path in (baseline.README_EN, baseline.README_ES):
        content = generated[path].decode()
        assert "Home%20Assistant-2026.12.1-" in content
        assert "2026.12.1" in content
        assert (
            "not claimed as tested" in content or "no se declaran probadas" in content
        )
    development_text = generated[baseline.DEVELOPMENT_DOC].decode()
    assert "https://github.com/home-assistant/core/blob/2026.12.1/" in development_text
    assert "Historical HA 2024.6.0 benchmark." in development_text

    snapshot = {path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS}
    assert sync.main(["--check", "--requirements", str(requirements)]) == 0
    assert {
        path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS
    } == snapshot
    assert (
        sync.main(
            [
                "--sync",
                "--ha-version",
                TARGET_VERSION,
                "--requirements",
                str(requirements),
            ]
        )
        == 0
    )
    assert {
        path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS
    } == snapshot


@pytest.mark.parametrize("path", ("requirements_test.txt", *baseline.SUPPORT_PATHS))
def test_check_reports_each_managed_file_drift_without_writing(
    path: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _install_fake_environment(monkeypatch)
    requirements = tmp_path / "requirements_test.txt"
    requirements.write_text(
        sync.render_stack_block(
            sync.expected_stack(
                FIXTURES / "new" / "components", ha_version=TARGET_VERSION
            )
        ),
        encoding="utf-8",
    )
    _copy_managed_files(tmp_path)
    managed_file = tmp_path / path
    if path == "requirements_test.txt":
        managed_file.write_text(
            managed_file.read_text(encoding="utf-8").replace(
                f"homeassistant=={TARGET_VERSION}", "homeassistant==2026.11.3"
            ),
            encoding="utf-8",
        )
    else:
        managed_file.write_text(
            managed_file.read_text(encoding="utf-8") + "drift\n", encoding="utf-8"
        )
    before = {item: (tmp_path / item).read_bytes() for item in baseline.UPGRADE_PATHS}

    assert sync.main(["--check", "--requirements", str(requirements)]) == 1
    assert path in capsys.readouterr().err
    assert {
        item: (tmp_path / item).read_bytes() for item in baseline.UPGRADE_PATHS
    } == before


@pytest.mark.parametrize("marker_state", ("missing", "ambiguous"))
def test_sync_fails_on_invalid_marker_before_writing_anything(
    marker_state: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _install_fake_environment(monkeypatch)
    requirements = tmp_path / "requirements_test.txt"
    original_requirements = sync.render_stack_block(
        sync.expected_stack(FIXTURES / "new" / "components", ha_version="2026.11.3")
    )
    requirements.write_text(original_requirements, encoding="utf-8")
    _copy_managed_files(tmp_path)
    readme = tmp_path / baseline.README_EN
    original = readme.read_text(encoding="utf-8")
    corrupted = (
        original.replace(baseline._README_START, "<!-- removed -->", 1)
        if marker_state == "missing"
        else original + f"\n{baseline._README_START}\n"
    )
    readme.write_text(corrupted, encoding="utf-8")
    original_readme = readme.read_bytes()

    assert (
        sync.main(
            [
                "--sync",
                "--ha-version",
                TARGET_VERSION,
                "--requirements",
                str(requirements),
            ]
        )
        == 1
    )
    assert "exactly one ordered" in capsys.readouterr().err
    assert requirements.read_text(encoding="utf-8") == original_requirements
    assert readme.read_bytes() == original_readme


def test_invalid_version_and_malformed_hacs_fail_visibly() -> None:
    with pytest.raises(baseline.SupportBaselineError, match="invalid Home Assistant"):
        baseline.synchronize_support_texts({}, "2026.12")

    with pytest.raises(baseline.SupportBaselineError, match="invalid JSON"):
        baseline._hacs_text("not-json", TARGET_VERSION)

    with pytest.raises(baseline.SupportBaselineError, match="invalid homeassistant"):
        baseline._hacs_text('{"homeassistant": "latest"}', TARGET_VERSION)
