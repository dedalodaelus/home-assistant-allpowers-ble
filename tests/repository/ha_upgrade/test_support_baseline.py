"""Offline tests for selected Home Assistant support declarations."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from scripts.repository.ha_upgrade import support_baseline as baseline
from scripts.repository.ha_upgrade import sync_ha_test_deps as sync

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "ha_test_deps"
TARGET_VERSION = "2026.12.3"


def _support_fixture(
    version: str, minimum_version: str = "2026.11.3"
) -> dict[str, str]:
    source = {
        baseline.CANDIDATE_REQUIREMENTS: (
            "# Advisory only; requirements_test.txt remains the selected HA baseline.\n"
            "homeassistant==2026.11.3\n"
        ),
        baseline.HACS_CONFIG: (
            f'{{"name": "fixture", "homeassistant": "{minimum_version}", "zip_release": true}}\n'
        ),
        baseline.README_EN: (
            "Independent project introduction.\n"
            f"{baseline._BADGE_START}\nold\n{baseline._BADGE_END}\n\n"
            f"{baseline._README_START}\nold\n{baseline._README_END}\n"
        ),
        baseline.README_ES: (
            "Introducción independiente del proyecto.\n"
            f"{baseline._BADGE_START}\nold\n{baseline._BADGE_END}\n\n"
            f"{baseline._README_START}\nold\n{baseline._README_END}\n"
        ),
        baseline.DEVELOPMENT_DOC: (
            "Development introduction.\n"
            f"{baseline._DOC_START}\nold\n{baseline._DOC_END}\n"
        ),
        baseline.USER_GUIDE_EN: (
            f"## Requirements\n{baseline._GUIDE_START}\nold\n{baseline._GUIDE_END}\n"
        ),
        baseline.USER_GUIDE_ES: (
            f"## Requisitos\n{baseline._GUIDE_START}\nold\n{baseline._GUIDE_END}\n"
        ),
        baseline.COMPATIBILITY_DOC: (
            "## Home Assistant version\n"
            f"{baseline._COMPATIBILITY_START}\nold\n{baseline._COMPATIBILITY_END}\n"
        ),
    }
    return baseline.synchronize_support_texts(source, version)


def _copy_managed_files(
    root: Path, version: str, minimum_version: str = "2026.11.3"
) -> None:
    for path, text in _support_fixture(version, minimum_version).items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def _install_fake_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync, "ROOT", Path.cwd())
    monkeypatch.setattr(sync, "ensure_legacy_fixture_absent", lambda: None)
    expected = sync.expected_stack(
        FIXTURES / "new" / "components", ha_version=TARGET_VERSION
    )

    def installed_version(distribution: str) -> str:
        name = canonicalize_name(distribution)
        if name in {sync.HA_DISTRIBUTION, sync.FIXTURE_DISTRIBUTION}:
            return TARGET_VERSION
        requirement = Requirement(expected[name])
        return next(iter(requirement.specifier)).version

    monkeypatch.setattr(sync, "installed_version", installed_version)
    monkeypatch.setattr(
        sync,
        "components_root_for_ha",
        lambda: FIXTURES / "new" / "components",
    )


@pytest.mark.parametrize(
    ("scenario", "status", "diagnostics"),
    (
        ("matching", 0, ("component manifest pins are synchronized",)),
        ("wrong-version", 1, ("bleak: expected bleak==", "observed 99.0")),
        ("missing", 1, ("bleak: expected bleak==", "observed missing")),
        ("incompatible-python", 1, ("bleak==", "requires Python <3")),
        ("declaration-drift", 1, ("bleak: expected bleak==", "found bleak==99.0")),
    ),
    ids=(
        "matching",
        "wrong-version",
        "missing",
        "incompatible-python",
        "declaration-drift",
    ),
)
def test_actual_check_cli_validates_component_distribution_metadata(
    scenario: str,
    status: int,
    diagnostics: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The real CLI detects installed and declared component-stack failures read-only."""
    expected = sync.expected_stack(
        FIXTURES / "old" / "components", ha_version="2026.10.4"
    )
    bleak = canonicalize_name("bleak")
    declared = dict(expected)
    if scenario == "declaration-drift":
        declared[bleak] = "bleak==99.0"

    requirements = tmp_path / "requirements_test.txt"
    requirements.write_text(sync.render_stack_block(declared), encoding="utf-8")
    _copy_managed_files(tmp_path, "2026.10.4", minimum_version="2026.10.4")
    versions = {
        name: next(iter(Requirement(requirement).specifier)).version
        for name, requirement in declared.items()
    }
    incompatible_python: set[str] = set()
    if scenario == "wrong-version":
        versions[bleak] = "99.0"
    elif scenario == "missing":
        versions.pop(bleak)
    elif scenario == "incompatible-python":
        incompatible_python.add(bleak)

    def distribution(name: str) -> SimpleNamespace:
        normalized = canonicalize_name(name)
        if normalized not in versions:
            raise sync.metadata.PackageNotFoundError(name)
        return SimpleNamespace(
            version=versions[normalized],
            metadata={
                "Requires-Python": "<3" if normalized in incompatible_python else ">=3"
            },
            requires=(expected["pytest-xdist"],)
            if normalized == canonicalize_name(sync.FIXTURE_DISTRIBUTION)
            else (),
        )

    def missing_legacy_fixture(name: str) -> None:
        if canonicalize_name(name) == canonicalize_name(
            sync.LEGACY_FIXTURE_DISTRIBUTION
        ):
            raise sync.metadata.PackageNotFoundError(name)
        pytest.fail(f"unexpected version lookup for {name}")

    monkeypatch.setattr(sync.metadata, "distribution", distribution)
    monkeypatch.setattr(sync.metadata, "version", missing_legacy_fixture)
    monkeypatch.setattr(
        sync,
        "components_root_for_ha",
        lambda: FIXTURES / "old" / "components",
    )
    before = {path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS}

    result = sync.main(["--check", "--requirements", str(requirements)])

    assert result == status
    output = capsys.readouterr()
    diagnostic = output.out if status == 0 else output.err
    for expected_diagnostic in diagnostics:
        assert expected_diagnostic in diagnostic
    assert {
        path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS
    } == before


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
    _copy_managed_files(tmp_path, "2026.11.3")
    hacs_before = (tmp_path / baseline.HACS_CONFIG).read_bytes()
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
    assert "Synchronized HA 2026.12.3" in capsys.readouterr().out

    generated = {
        path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS
    }
    assert b"homeassistant==2026.12.3" in generated["requirements_test.txt"]
    assert (
        b"pytest-homeassistant[bluetooth]==2026.12.3"
        in generated["requirements_test.txt"]
    )
    assert b"homeassistant==2026.12.3" in generated[baseline.CANDIDATE_REQUIREMENTS]
    assert generated[baseline.HACS_CONFIG] == hacs_before
    for path in (baseline.README_EN, baseline.README_ES):
        content = generated[path].decode()
        assert "Home%20Assistant-2026.12.3-" in content
        assert "2026.12.3" in content
        assert "2026.11.3" in content
        assert (
            "not claimed as tested" in content or "no se declaran probadas" in content
        )
    development_text = generated[baseline.DEVELOPMENT_DOC].decode()
    assert "https://github.com/home-assistant/core/blob/2026.12.3/" in development_text
    assert "Historical HA 2024.6.0 benchmark." in development_text
    assert "selected test release is Home Assistant `2026.12.3`" in development_text
    assert "The HACS minimum is\n`2026.11.3`" in development_text
    assert (
        "Home Assistant **2026.12.3** is the selected release"
        in generated[baseline.USER_GUIDE_EN].decode()
    )
    assert (
        "Home Assistant **2026.12.3** es la versión seleccionada"
        in generated[baseline.USER_GUIDE_ES].decode()
    )
    assert (
        "The selected Home Assistant Core test release is"
        in generated[baseline.COMPATIBILITY_DOC].decode()
    )
    assert "**2026.12.3**" in generated[baseline.COMPATIBILITY_DOC].decode()
    assert "**2026.11.3**" in generated[baseline.COMPATIBILITY_DOC].decode()
    assert (
        "do not validate physical BLE behavior"
        in generated[baseline.COMPATIBILITY_DOC].decode()
    )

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


def test_minimum_equal_to_selected_version_is_valid() -> None:
    support = _support_fixture(TARGET_VERSION, minimum_version=TARGET_VERSION)

    generated = baseline.synchronize_support_texts(support, TARGET_VERSION)

    assert generated[baseline.HACS_CONFIG] == support[baseline.HACS_CONFIG]
    assert TARGET_VERSION in generated[baseline.README_EN]
    assert TARGET_VERSION in generated[baseline.COMPATIBILITY_DOC]


def test_minimum_versions_are_compared_numerically() -> None:
    support = _support_fixture("2026.10.0", minimum_version="2026.9.9")

    generated = baseline.synchronize_support_texts(support, "2026.10.0")

    assert generated[baseline.HACS_CONFIG] == support[baseline.HACS_CONFIG]
    assert "2026.10.0" in generated[baseline.README_EN]
    assert "2026.9.9" in generated[baseline.README_EN]


def test_minimum_above_selected_fails_before_sync_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _install_fake_environment(monkeypatch)
    requirements = tmp_path / "requirements_test.txt"
    requirements.write_text(
        sync.render_stack_block(
            sync.expected_stack(FIXTURES / "new" / "components", ha_version="2026.11.3")
        ),
        encoding="utf-8",
    )
    _copy_managed_files(tmp_path, "2026.11.3")
    hacs = tmp_path / baseline.HACS_CONFIG
    hacs.write_text(
        hacs.read_text(encoding="utf-8").replace("2026.11.3", "2026.12.4"),
        encoding="utf-8",
    )
    before = {path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS}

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
    assert (
        "minimum 2026.12.4 exceeds selected test version 2026.12.3"
        in capsys.readouterr().err
    )
    assert {path: (tmp_path / path).read_bytes() for path in before} == before


def test_check_rejects_a_hacs_only_minimum_change_without_writing(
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
    _copy_managed_files(tmp_path, TARGET_VERSION)
    hacs = tmp_path / baseline.HACS_CONFIG
    hacs.write_text(
        hacs.read_text(encoding="utf-8").replace("2026.11.3", "2026.12.4"),
        encoding="utf-8",
    )
    before = {path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS}

    assert sync.main(["--check", "--requirements", str(requirements)]) == 1
    assert (
        "minimum 2026.12.4 exceeds selected test version 2026.12.3"
        in capsys.readouterr().err
    )
    assert {path: (tmp_path / path).read_bytes() for path in before} == before


@pytest.mark.parametrize(
    ("path", "managed_text"),
    (
        ("requirements_test.txt", "pytest-homeassistant[bluetooth]==2026.12.3"),
        (baseline.CANDIDATE_REQUIREMENTS, "homeassistant==2026.12.3"),
        (baseline.README_EN, "Home%20Assistant-2026.12.3-"),
        (baseline.README_EN, "Home Assistant **2026.12.3**"),
        (baseline.README_ES, "Home%20Assistant-2026.12.3-"),
        (baseline.README_ES, "Home Assistant **2026.12.3**"),
        (
            baseline.DEVELOPMENT_DOC,
            "selected test release is Home Assistant `2026.12.3`",
        ),
        (baseline.DEVELOPMENT_DOC, "core/blob/2026.12.3/"),
        (baseline.USER_GUIDE_EN, "Home Assistant **2026.12.3**"),
        (baseline.USER_GUIDE_ES, "Home Assistant **2026.12.3**"),
        (baseline.COMPATIBILITY_DOC, "**2026.12.3**"),
    ),
)
def test_check_reports_each_managed_file_drift_without_writing(
    path: str,
    managed_text: str,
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
    _copy_managed_files(tmp_path, TARGET_VERSION)
    assert sync.main(["--check", "--requirements", str(requirements)]) == 0
    managed_file = tmp_path / path
    original_text = managed_file.read_text(encoding="utf-8")
    assert managed_text in original_text
    replacement = managed_text.replace("2026.12.3", "2026.11.3")
    managed_file.write_text(
        original_text.replace(managed_text, replacement, 1), encoding="utf-8"
    )
    before = {item: (tmp_path / item).read_bytes() for item in baseline.UPGRADE_PATHS}

    assert sync.main(["--check", "--requirements", str(requirements)]) == 1
    assert path in capsys.readouterr().err
    assert {
        item: (tmp_path / item).read_bytes() for item in baseline.UPGRADE_PATHS
    } == before


def test_check_accepts_unmanaged_markdown_edits_without_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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
    _copy_managed_files(tmp_path, TARGET_VERSION)
    readme = tmp_path / baseline.README_EN
    readme.write_text(
        readme.read_text(encoding="utf-8") + "\nUnmanaged editorial update.\n",
        encoding="utf-8",
    )
    before = {path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS}

    assert sync.main(["--check", "--requirements", str(requirements)]) == 0
    assert {path: (tmp_path / path).read_bytes() for path in before} == before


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
    _copy_managed_files(tmp_path, "2026.11.3")
    readme = tmp_path / baseline.README_EN
    original = readme.read_text(encoding="utf-8")
    corrupted = (
        original.replace(baseline._README_START, "<!-- removed -->", 1)
        if marker_state == "missing"
        else original + f"\n{baseline._README_START}\n"
    )
    readme.write_text(corrupted, encoding="utf-8")
    before = {item: (tmp_path / item).read_bytes() for item in baseline.UPGRADE_PATHS}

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
    assert {item: (tmp_path / item).read_bytes() for item in before} == before


def test_invalid_version_and_malformed_hacs_fail_visibly() -> None:
    with pytest.raises(baseline.SupportBaselineError, match="invalid Home Assistant"):
        baseline.synchronize_support_texts({}, "2026.12")

    with pytest.raises(baseline.SupportBaselineError, match="invalid JSON"):
        baseline._hacs_text("not-json")

    with pytest.raises(baseline.SupportBaselineError, match="invalid homeassistant"):
        baseline._hacs_text('{"homeassistant": "latest"}')

    with pytest.raises(baseline.SupportBaselineError, match="unambiguous"):
        baseline._hacs_text(
            '{"homeassistant": "2026.11.3", "homeassistant": "2026.11.3"}'
        )
