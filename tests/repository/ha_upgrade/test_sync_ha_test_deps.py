"""Offline tests for synchronizing test requirements with HA manifests."""

from __future__ import annotations

import base64
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
import zipfile

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from scripts.repository.ha_upgrade import stack_requirements
from scripts.repository.ha_upgrade import sync_ha_test_deps as sync
from scripts.repository.ha_upgrade import support_baseline as baseline

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "ha_test_deps"
UNMANAGED_REQUIREMENTS = "pytest>=9,<10\nruff==0.17.4\n"
FIXTURE_XDIST_REQUIREMENTS = {
    "old": ("pytest-xdist==3.8.0",),
    "new": ("pytest-xdist==3.8.0",),
}


def _expected(release: str, *, ha_version: str) -> dict[str, str]:
    return sync.expected_stack(
        FIXTURES / release / "components",
        ha_version=ha_version,
        fixture_requirements=FIXTURE_XDIST_REQUIREMENTS[release],
    )


def _requirements_text(expected: dict[str, str]) -> str:
    return sync.render_stack_block(expected) + "\n" + UNMANAGED_REQUIREMENTS


def _write_support_tree(
    root: Path, version: str, minimum_version: str = "2026.11.3"
) -> None:
    source_root = Path(__file__).resolve().parents[3]
    source = {
        path: (source_root / path).read_text(encoding="utf-8")
        for path in baseline.SUPPORT_PATHS
    }
    source[baseline.HACS_CONFIG] = source[baseline.HACS_CONFIG].replace(
        "2026.11.3", minimum_version
    )
    for path, content in baseline.synchronize_support_texts(source, version).items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _write_wheel(
    wheelhouse: Path,
    requirement_text: str,
    *,
    dependencies: tuple[str, ...] = (),
) -> None:
    requirement = Requirement(requirement_text)
    version = next(iter(requirement.specifier)).version
    name = canonicalize_name(requirement.name)
    wheel_name = name.replace("-", "_")
    dist_info = f"{wheel_name}-{version}.dist-info"
    metadata_lines = [
        "Metadata-Version: 2.1",
        f"Name: {requirement.name}",
        f"Version: {version}",
    ]
    if "bluetooth" in requirement.extras:
        metadata_lines.append("Provides-Extra: bluetooth")
    metadata_lines.extend(f"Requires-Dist: {item}" for item in dependencies)
    contents = {
        f"{dist_info}/METADATA": ("\n".join(metadata_lines) + "\n").encode(),
        f"{dist_info}/WHEEL": (
            b"Wheel-Version: 1.0\nGenerator: focused-test\n"
            b"Root-Is-Purelib: true\nTag: py3-none-any\n"
        ),
    }
    record_lines = []
    for path, data in contents.items():
        digest = base64.urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
        record_lines.append(f"{path},sha256={digest},{len(data)}")
    record_lines.append(f"{dist_info}/RECORD,,")
    contents[f"{dist_info}/RECORD"] = ("\n".join(record_lines) + "\n").encode()
    wheelhouse.mkdir(parents=True, exist_ok=True)
    wheel_path = wheelhouse / f"{wheel_name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel_path, "w") as archive:
        for path, data in contents.items():
            archive.writestr(path, data)


def test_manifest_pins_are_read_from_selected_components() -> None:
    expected = _expected("old", ha_version="2026.10.4")

    assert expected["homeassistant"] == "homeassistant==2026.10.4"
    assert expected["pytest-homeassistant"] == (
        "pytest-homeassistant[bluetooth]==2026.10.4"
    )
    assert expected["pytest-xdist"] == "pytest-xdist==3.8.0"
    assert expected["bleak"] == "bleak==3.0.2"
    assert expected["bleak-esphome"] == "bleak-esphome==4.0.0"
    assert expected["aioesphomeapi"] == "aioesphomeapi==46.6.0"
    assert expected["aiousbwatcher"] == "aiousbwatcher==1.1.2"
    assert expected["serialx"] == "serialx==1.11.0"
    assert len(expected) == 15


def test_fixture_xdist_pin_is_generated_and_must_be_exact() -> None:
    expected = sync.expected_stack(
        FIXTURES / "new" / "components",
        ha_version="2026.11.3",
        fixture_requirements=("pytest-xdist==3.9.0",),
    )

    assert expected["pytest-xdist"] == "pytest-xdist==3.9.0"
    with pytest.raises(sync.SyncError, match="one exact == pin"):
        sync.expected_stack(
            FIXTURES / "new" / "components",
            ha_version="2026.11.3",
            fixture_requirements=("pytest-xdist>=3.8.0",),
        )


def test_selected_manifest_version_changes_generated_pins() -> None:
    old = _expected("old", ha_version="2026.10.4")
    new = _expected("new", ha_version="2026.11.3")

    assert old["bleak-esphome"] == "bleak-esphome==4.0.0"
    assert new["bleak-esphome"] == "bleak-esphome==4.1.0"
    assert old["serialx"] == "serialx==1.11.0"
    assert new["serialx-next"] == "serialx-next==1.15.1"
    assert new["homeassistant"] == "homeassistant==2026.11.3"
    assert new["pytest-homeassistant"] == ("pytest-homeassistant[bluetooth]==2026.11.3")


def test_manifest_topology_changes_are_emitted_as_removals_and_additions() -> None:
    old = _expected("old", ha_version="2026.10.4")
    new = _expected("new", ha_version="2026.11.3")

    assert {"aiousbwatcher", "serialx"} <= old.keys()
    assert {"aiousbwatcher", "serialx"}.isdisjoint(new)
    assert new["usbwatcher"] == "usbwatcher==1.2.0"
    assert new["serialx-next"] == "serialx-next==1.15.1"
    assert new["usbserial"] == "usbserial==2.0.0"


def test_sync_is_deterministic_idempotent_and_check_is_read_only() -> None:
    expected = _expected("new", ha_version="2026.11.3")
    initial = (
        "# unrelated requirements\n"
        + sync.render_stack_block(_expected("old", ha_version="2026.10.4"))
        + "\n"
        + UNMANAGED_REQUIREMENTS
    )

    updated = sync.synchronize_text(initial, expected)

    assert updated != initial
    assert "pytest>=9,<10" in updated
    assert "ruff==0.17.4" in updated
    assert sync.synchronize_text(updated, expected) == updated
    before_check = updated
    assert sync.validate_requirements_text(updated, expected) == []
    assert updated == before_check


def test_topology_sync_preserves_unmanaged_requirements_and_is_repeatable() -> None:
    old = _expected("old", ha_version="2026.10.4")
    new = _expected("new", ha_version="2026.11.3")
    initial = _requirements_text(old)

    generated = sync.synchronize_text(initial, new)

    assert "pytest>=9,<10\nruff==0.17.4\n" in generated
    assert "aiousbwatcher==1.1.2" not in generated
    assert "serialx==1.11.0" not in generated
    assert "serialx-next==1.15.1" in generated
    assert sync.synchronize_text(generated, new) == generated


def test_sync_cli_updates_selected_stack_then_check_accepts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    requirements = tmp_path / "requirements_test.txt"
    old = _expected("old", ha_version="2026.10.4")
    requirements.write_text(_requirements_text(old), encoding="utf-8")
    _write_support_tree(tmp_path, "2026.10.4", minimum_version="2026.10.4")
    versions = {
        sync.HA_DISTRIBUTION: "2026.11.3",
        sync.FIXTURE_DISTRIBUTION: "2026.11.3",
    }
    monkeypatch.setattr(sync, "installed_version", lambda name: versions[name])
    monkeypatch.setattr(
        sync,
        "components_root_for_ha",
        lambda: FIXTURES / "new" / "components",
    )

    assert (
        sync.main(
            [
                "--sync",
                "--ha-version",
                "2026.11.3",
                "--requirements",
                str(requirements),
            ]
        )
        == 0
    )
    updated = requirements.read_text(encoding="utf-8")
    assert "homeassistant==2026.11.3" in updated
    assert "pytest-homeassistant[bluetooth]==2026.11.3" in updated
    assert "bleak-esphome==4.1.0" in updated
    assert "serialx-next==1.15.1" in updated
    versions.update(
        {
            name: next(iter(Requirement(requirement).specifier)).version
            for name, requirement in _expected("new", ha_version="2026.11.3").items()
            if name not in {sync.HA_DISTRIBUTION, sync.FIXTURE_DISTRIBUTION}
        }
    )
    monkeypatch.setattr(sync, "ensure_legacy_fixture_absent", lambda: None)
    assert sync.main(["--check", "--requirements", str(requirements)]) == 0
    assert requirements.read_text(encoding="utf-8") == updated
    assert "Synchronized HA 2026.11.3" in capsys.readouterr().out


def test_generated_stack_survives_real_offline_resolver_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.repository.ha_upgrade.test_ha_upgrade_publisher import (
        BRANCH,
        FakeGitHubAPI,
        _git,
        _publish,
    )
    from scripts.repository.ha_upgrade.validate_ha_candidate import (
        validate_upgrade_paths,
    )

    uv = shutil.which("uv")
    assert uv is not None, "uv is required by the repository test environment"
    selected_version = "2026.11.3"
    source_version = "2026.10.4"
    expected_source = _expected("old", ha_version=source_version)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "devel")
    _git(repo, "config", "user.name", "Upgrade integration test")
    _git(repo, "config", "user.email", "upgrade@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")
    requirements = repo / "requirements_test.txt"
    requirements.write_text(
        sync.render_stack_block(expected_source) + "\ntest-conflictor==1.0\n",
        encoding="utf-8",
    )
    _write_support_tree(repo, source_version, minimum_version=source_version)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline: add unmanaged resolver conflict")
    source_sha = _git(repo, "rev-parse", "HEAD")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(
        sync,
        "installed_version",
        lambda name: (
            selected_version
            if name in {sync.HA_DISTRIBUTION, sync.FIXTURE_DISTRIBUTION}
            else pytest.fail(f"unexpected distribution lookup for {name}")
        ),
    )
    monkeypatch.setattr(sync, "ensure_legacy_fixture_absent", lambda: None)
    monkeypatch.setattr(
        sync,
        "components_root_for_ha",
        lambda: FIXTURES / "new" / "components",
    )

    api = FakeGitHubAPI(source_sha)
    source_contents = {
        path: (repo / path).read_bytes() for path in baseline.UPGRADE_PATHS
    }
    api.base_contents.update(source_contents)
    base_entries = {
        path: api._entry(content) for path, content in source_contents.items()
    }
    api.trees[api.base_tree_sha] = base_entries
    for path, entry in base_entries.items():
        api.blobs[entry["sha"]] = source_contents[path]

    assert (
        sync.main(
            [
                "--sync",
                "--ha-version",
                selected_version,
                "--requirements",
                str(requirements),
            ]
        )
        == 0
    )
    generated_requirements = requirements.read_text(encoding="utf-8")
    expected = _expected("new", ha_version=selected_version)
    assert sync.validate_requirements_text(generated_requirements, expected) == []
    changed_paths = _git(repo, "diff", "--name-only", source_sha).splitlines()
    assert set(changed_paths) == set(baseline.UPGRADE_PATHS) - {baseline.HACS_CONFIG}
    assert validate_upgrade_paths(changed_paths) == []

    proposal_url = _publish(repo, source_sha, api, selected_version)
    assert proposal_url is not None and proposal_url.endswith("/pull/17")
    proposal_sha = api.refs[BRANCH]
    proposal_commit = api.commits[proposal_sha]
    assert proposal_commit["parents"] == [{"sha": source_sha}]
    assert proposal_commit["commit"]["verification"]["verified"] is True
    proposal_tree_sha = proposal_commit["commit"]["tree"]["sha"]
    proposal_tree = api.trees[proposal_tree_sha]
    assert {
        path: api.blobs[proposal_tree[path]["sha"]] for path in baseline.UPGRADE_PATHS
    } == {path: (repo / path).read_bytes() for path in baseline.UPGRADE_PATHS}
    proposal_body = api.prs[0]["body"]
    assert source_sha in proposal_body
    assert "prepared pending its ordinary CI checks" in proposal_body
    assert (
        "does not claim that dependency resolution, static analysis, or tests passed"
        in proposal_body
    )

    wheelhouse = tmp_path / "wheelhouse"
    for requirement in expected.values():
        _write_wheel(wheelhouse, requirement)
    _write_wheel(wheelhouse, "bleak-esphome==4.0.0")
    _write_wheel(
        wheelhouse,
        "test-conflictor==1.0",
        dependencies=("bleak-esphome==4.0.0",),
    )
    control_requirements = tmp_path / "control-requirements.txt"
    control_requirements.write_text(
        generated_requirements.replace("test-conflictor==1.0\n", ""),
        encoding="utf-8",
    )
    assert (
        sync.validate_requirements_text(
            requirements.read_text(encoding="utf-8"), expected
        )
        == []
    )
    venv = tmp_path / "resolver-venv"
    monkeypatch.setenv("UV_NO_CONFIG", "1")
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    venv_result = subprocess.run(
        [
            uv,
            "venv",
            "--offline",
            "--no-project",
            "--python",
            sys.executable,
            str(venv),
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    assert venv_result.returncode == 0, venv_result.stdout + venv_result.stderr

    def resolve(path: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                uv,
                "pip",
                "install",
                "--dry-run",
                "--offline",
                "--no-index",
                "--find-links",
                str(wheelhouse),
                "--python",
                str(venv / "bin" / "python"),
                "-r",
                str(path),
            ],
            capture_output=True,
            check=False,
            text=True,
            timeout=30,
        )

    control_result = resolve(control_requirements)
    assert control_result.returncode == 0, control_result.stdout + control_result.stderr
    conflict_result = resolve(requirements)
    assert conflict_result.returncode != 0
    assert "bleak" in (conflict_result.stdout + conflict_result.stderr).lower()
    assert api.refs[BRANCH] == proposal_sha
    assert api.prs[0]["head"]["sha"] == proposal_sha


def test_sync_of_alternate_requirements_tree_does_not_mutate_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    checkout_requirements = checkout / "requirements_test.txt"
    checkout_requirements.write_text(
        _requirements_text(_expected("new", ha_version="2026.12.1")),
        encoding="utf-8",
    )
    _write_support_tree(checkout, "2026.12.1")
    monkeypatch.setattr(sync, "ROOT", checkout)
    before_checkout = {
        path: (checkout / path).read_bytes() for path in baseline.UPGRADE_PATHS
    }

    independent = tmp_path / "independent-2026.11.3"
    independent.mkdir()
    requirements = independent / "requirements_test.txt"
    requirements.write_text(
        _requirements_text(_expected("old", ha_version="2026.10.4")),
        encoding="utf-8",
    )
    _write_support_tree(independent, "2026.10.4", minimum_version="2026.10.4")
    versions = {
        sync.HA_DISTRIBUTION: "2026.11.3",
        sync.FIXTURE_DISTRIBUTION: "2026.11.3",
    }
    monkeypatch.setattr(sync, "installed_version", lambda name: versions[name])
    monkeypatch.setattr(
        sync,
        "components_root_for_ha",
        lambda: FIXTURES / "new" / "components",
    )

    assert (
        sync.main(
            [
                "--sync",
                "--ha-version",
                "2026.11.3",
                "--requirements",
                str(requirements),
            ]
        )
        == 0
    )

    updated_requirements = requirements.read_text(encoding="utf-8")
    assert "homeassistant==2026.11.3" in updated_requirements
    updated_support = baseline.read_support_texts(independent)
    assert baseline.validate_support_texts(updated_support, "2026.11.3") == []
    assert {
        path: (checkout / path).read_bytes() for path in baseline.UPGRADE_PATHS
    } == before_checkout


def test_check_rejects_stale_manifest_pin_without_modifying_input() -> None:
    expected = _expected("old", ha_version="2026.10.4")
    stale = _requirements_text(expected).replace(
        "bleak-esphome==4.0.0", "bleak-esphome==4.1.0"
    )

    errors = sync.validate_requirements_text(stale, expected)

    assert any("bleak-esphome" in error for error in errors)
    assert "bleak-esphome==4.1.0" in stale


def test_check_rejects_unreviewed_duplicate_override_outside_managed_block() -> None:
    expected = _expected("old", ha_version="2026.10.4")
    text = _requirements_text(expected) + "bleak-esphome==4.1.0\n"

    errors = sync.validate_requirements_text(text, expected)

    assert any("outside the managed block" in error for error in errors)


def test_check_rejects_fixture_version_mismatch() -> None:
    mismatched = _requirements_text(_expected("old", ha_version="2026.10.4")).replace(
        "pytest-homeassistant[bluetooth]==2026.10.4",
        "pytest-homeassistant[bluetooth]==2026.11.3",
    )

    with pytest.raises(sync.SyncError, match="must match the selected Home Assistant"):
        sync.selected_ha_version_from_requirements(mismatched)


def test_official_fixture_requires_bluetooth_extra() -> None:
    without_extra = _requirements_text(
        _expected("old", ha_version="2026.10.4")
    ).replace(
        "pytest-homeassistant[bluetooth]==2026.10.4",
        "pytest-homeassistant==2026.10.4",
    )

    with pytest.raises(sync.SyncError, match="must include the 'bluetooth' extra"):
        sync.selected_ha_version_from_requirements(without_extra)


def test_check_cli_uses_requirement_versions_without_duplicated_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sync, "ROOT", tmp_path)
    requirements = tmp_path / "requirements_test.txt"
    original = _requirements_text(_expected("old", ha_version="2026.10.4"))
    requirements.write_text(original, encoding="utf-8")
    versions = {
        sync.HA_DISTRIBUTION: "2026.10.4",
        sync.FIXTURE_DISTRIBUTION: "2026.10.4",
        **{
            name: next(iter(Requirement(requirement).specifier)).version
            for name, requirement in _expected("old", ha_version="2026.10.4").items()
            if name not in {sync.HA_DISTRIBUTION, sync.FIXTURE_DISTRIBUTION}
        },
    }
    monkeypatch.setattr(sync, "installed_version", lambda name: versions[name])
    monkeypatch.setattr(sync, "ensure_legacy_fixture_absent", lambda: None)
    monkeypatch.setattr(
        sync,
        "components_root_for_ha",
        lambda: FIXTURES / "old" / "components",
    )
    source_root = Path(__file__).resolve().parents[3]
    support_texts = {
        path: (source_root / path).read_text(encoding="utf-8")
        for path in baseline.SUPPORT_PATHS
    }
    support_texts[baseline.HACS_CONFIG] = support_texts[baseline.HACS_CONFIG].replace(
        "2026.11.3", "2026.10.4"
    )
    old_support = baseline.synchronize_support_texts(support_texts, "2026.10.4")
    for path, content in old_support.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    assert sync.main(["--check", "--requirements", str(requirements)]) == 0
    assert requirements.read_text(encoding="utf-8") == original
    assert "2026.10.4" in capsys.readouterr().out


def test_check_rejects_installed_versions_that_differ_from_requirements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    requirements = tmp_path / "requirements_test.txt"
    requirements.write_text(
        _requirements_text(_expected("old", ha_version="2026.10.4")),
        encoding="utf-8",
    )
    versions = {
        sync.HA_DISTRIBUTION: "2026.10.4",
        sync.FIXTURE_DISTRIBUTION: "2026.11.3",
        **{
            name: next(iter(Requirement(requirement).specifier)).version
            for name, requirement in _expected("old", ha_version="2026.10.4").items()
            if name not in {sync.HA_DISTRIBUTION, sync.FIXTURE_DISTRIBUTION}
        },
    }
    monkeypatch.setattr(sync, "installed_version", lambda name: versions[name])
    monkeypatch.setattr(sync, "ensure_legacy_fixture_absent", lambda: None)

    assert sync.main(["--check", "--requirements", str(requirements)]) == 1
    error = capsys.readouterr().err
    assert "pytest-homeassistant" in error
    assert "expected pytest-homeassistant[bluetooth]==2026.10.4" in error
    assert "observed 2026.11.3" in error


@pytest.mark.parametrize(
    ("observed", "error"),
    [("2.5", None), ("4.0", "observed 4.0"), (None, "observed missing")],
    ids=("matching", "incompatible-version", "missing-distribution"),
)
def test_installed_stack_checks_each_requirement(
    observed: str | None,
    error: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The selected HA and fixture cannot hide a bad component dependency."""
    requirements = {
        sync.HA_DISTRIBUTION: "homeassistant==2026.11.3",
        sync.FIXTURE_DISTRIBUTION: "pytest-homeassistant[bluetooth]==2026.11.3",
        "component-example": "component-example>=2,<3",
    }
    text = sync.render_stack_block(requirements)
    versions = {
        sync.HA_DISTRIBUTION: "2026.11.3",
        sync.FIXTURE_DISTRIBUTION: "2026.11.3",
        "component-example": observed,
    }

    def installed(distribution: str) -> str:
        version = versions[distribution]
        if version is None:
            raise sync.MissingDistributionError(f"{distribution} not installed")
        return version

    monkeypatch.setattr(sync, "installed_version", installed)
    monkeypatch.setattr(sync, "ensure_legacy_fixture_absent", lambda: None)

    if error is None:
        assert sync.validate_installed_stack(text) == "2026.11.3"
    else:
        with pytest.raises(sync.SyncError, match=error):
            sync.validate_installed_stack(text)


def test_installed_stack_skips_requirements_with_false_environment_markers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PEP 508 markers keep platform-specific declarations conditional."""
    text = sync.render_stack_block(
        {
            sync.HA_DISTRIBUTION: "homeassistant==2026.11.3",
            sync.FIXTURE_DISTRIBUTION: "pytest-homeassistant[bluetooth]==2026.11.3",
            "windows-only-package": "windows-only-package==1; sys_platform == 'win32'",
        }
    )
    versions = {
        sync.HA_DISTRIBUTION: "2026.11.3",
        sync.FIXTURE_DISTRIBUTION: "2026.11.3",
    }

    def installed(distribution: str) -> str:
        if distribution not in versions:
            pytest.fail(f"unexpected lookup for {distribution}")
        return versions[distribution]

    monkeypatch.setattr(sync, "installed_version", installed)
    monkeypatch.setattr(sync, "ensure_legacy_fixture_absent", lambda: None)

    assert sync.validate_installed_stack(text) == "2026.11.3"


def test_dependabot_ignores_match_all_managed_pins_and_leave_tools_eligible() -> None:
    expected = _expected("old", ha_version="2026.10.4")
    requirements = _requirements_text(expected)
    ignored = "\n".join(
        f'      - dependency-name: "{name}"' for name in sorted(expected)
    )
    dependabot = (
        "version: 2\nupdates:\n"
        "  - package-ecosystem: pip\n"
        "    directory: /\n"
        "    versioning-strategy: increase-if-necessary\n"
        "    ignore:\n"
        f"{ignored}\n"
    )

    assert sync.validate_dependabot_ignores(requirements, dependabot) == []
    assert "pytest" not in expected
    assert "ruff" not in expected


def test_dependabot_ignore_validation_detects_new_generated_stack_pin() -> None:
    expected = _expected("old", ha_version="2026.10.4")
    requirements = _requirements_text(expected).replace(
        "# END HA TEST STACK", "future-ha-library==2.0.0\n# END HA TEST STACK"
    )
    ignored = "\n".join(
        f'      - dependency-name: "{name}"' for name in sorted(expected)
    )
    dependabot = (
        "version: 2\nupdates:\n"
        "  - package-ecosystem: pip\n"
        "    directory: /\n"
        "    versioning-strategy: increase-if-necessary\n"
        "    ignore:\n"
        f"{ignored}\n"
    )

    errors = sync.validate_dependabot_ignores(requirements, dependabot)

    assert any("added ['future-ha-library']" in error for error in errors)


def test_dependabot_drift_reports_added_and_removed_managed_names() -> None:
    old = _expected("old", ha_version="2026.10.4")
    new = _expected("new", ha_version="2026.11.3")
    requirements = _requirements_text(new)
    ignored = "\n".join(f'      - dependency-name: "{name}"' for name in sorted(old))
    dependabot = (
        "version: 2\nupdates:\n"
        "  - package-ecosystem: pip\n"
        "    directory: /\n"
        "    versioning-strategy: increase-if-necessary\n"
        "    ignore:\n"
        f"{ignored}\n"
    )

    errors = sync.validate_dependabot_ignores(requirements, dependabot)

    assert any("added ['serialx-next', 'usbserial', 'usbwatcher']" in e for e in errors)
    assert any("removed ['aiousbwatcher', 'serialx']" in e for e in errors)
    assert "ruff" not in " ".join(errors)
    assert "pytest" not in " ".join(errors)


def test_dependabot_ignore_validation_rejects_version_scoped_stack_ignores() -> None:
    expected = _expected("old", ha_version="2026.10.4")
    requirements = _requirements_text(expected)
    ignored = "\n".join(
        f'      - dependency-name: "{name}"' for name in sorted(expected)
    )
    dependabot = (
        "version: 2\nupdates:\n"
        "  - package-ecosystem: pip\n"
        "    directory: /\n"
        "    versioning-strategy: increase-if-necessary\n"
        "    ignore:\n"
        f"{ignored}\n"
    ).replace(
        '      - dependency-name: "bleak"',
        '      - dependency-name: "bleak"\n        versions: ["*"]',
    )

    errors = sync.validate_dependabot_ignores(requirements, dependabot)

    assert any("exclude all versions" in error for error in errors)


def test_sync_requires_explicit_ha_selection() -> None:
    with pytest.raises(SystemExit):
        sync._parse_args(["--sync"])


def test_sync_no_longer_accepts_an_independent_fixture_version() -> None:
    with pytest.raises(SystemExit):
        sync._parse_args(
            ["--sync", "--ha-version", "2026.11.3", "--fixture-version", "2026.11.3"]
        )


def test_reused_environment_with_legacy_fixture_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sync.metadata,
        "version",
        lambda distribution: (
            "0.13.375"
            if distribution == sync.LEGACY_FIXTURE_DISTRIBUTION
            else pytest.fail(f"unexpected distribution lookup: {distribution}")
        ),
    )

    with pytest.raises(sync.SyncError, match="use a clean environment"):
        sync.ensure_legacy_fixture_absent()


def test_requirements_reject_the_legacy_fixture_distribution() -> None:
    expected = _expected("old", ha_version="2026.10.4")
    text = _requirements_text(expected).replace(
        "pytest-homeassistant[bluetooth]==2026.10.4",
        "pytest-homeassistant[bluetooth]==2026.10.4\npytest-homeassistant-custom-component==0.13.375",
    )

    with pytest.raises(
        sync.SyncError, match="legacy pytest-homeassistant-custom-component"
    ):
        sync.selected_ha_version_from_requirements(text)


def test_manifest_conflicts_across_components_are_rejected(tmp_path: Path) -> None:
    for component in stack_requirements.COMPONENTS:
        path = tmp_path / component / "manifest.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            f'{{"domain": "{component}", "requirements": []}}\n', encoding="utf-8"
        )
    (tmp_path / "bluetooth" / "manifest.json").write_text(
        '{"domain": "bluetooth", "requirements": ["bleak==3.0.2"]}\n',
        encoding="utf-8",
    )
    (tmp_path / "esphome" / "manifest.json").write_text(
        '{"domain": "esphome", "requirements": ["bleak==3.1.0"]}\n',
        encoding="utf-8",
    )

    with pytest.raises(sync.SyncError, match="manifests disagree on bleak"):
        sync.read_manifest_requirements(tmp_path)


def test_invalid_selected_version_is_rejected() -> None:
    with pytest.raises(sync.SyncError, match="invalid Home Assistant version"):
        _expected("old", ha_version="latest")


def test_missing_official_fixture_has_a_distinct_preparation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(distribution: str) -> object:
        if distribution == sync.FIXTURE_DISTRIBUTION:
            raise sync.metadata.PackageNotFoundError(distribution)
        pytest.fail(f"unexpected lookup for {distribution}")

    monkeypatch.setattr(sync.metadata, "distribution", missing)

    with pytest.raises(sync.SyncError, match="pytest-homeassistant is not installed"):
        sync.installed_version(sync.FIXTURE_DISTRIBUTION)


@pytest.mark.parametrize(
    ("ha_requires_python", "fixture_requires_python", "fixture_missing", "error_parts"),
    [
        (
            ">=3",
            ">=3",
            True,
            (
                "official pytest-homeassistant fixture matching HA 2026.11.3",
                "not installed",
            ),
        ),
        (
            "<3",
            ">=3",
            False,
            (
                "homeassistant==2026.11.3",
                "requires Python <3",
                "runner is using Python",
            ),
        ),
        (
            ">=3",
            "<3",
            False,
            (
                "pytest-homeassistant==2026.11.3",
                "requires Python <3",
                "runner is using Python",
            ),
        ),
    ],
    ids=("missing-fixture", "incompatible-ha-python", "incompatible-fixture-python"),
)
def test_sync_cli_reports_prerequisite_blockers_without_partial_writes(
    ha_requires_python: str,
    fixture_requires_python: str,
    fixture_missing: bool,
    error_parts: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    selected_version = "2026.11.3"
    requirements = tmp_path / "requirements_test.txt"
    original = _requirements_text(_expected("old", ha_version="2026.10.4"))
    requirements.write_text(original, encoding="utf-8")
    _write_support_tree(tmp_path, "2026.10.4", minimum_version="2026.10.4")
    protected_before = {
        path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS
    }
    distributions = {
        sync.HA_DISTRIBUTION: SimpleNamespace(
            version=selected_version,
            metadata={"Requires-Python": ha_requires_python},
        ),
        sync.FIXTURE_DISTRIBUTION: SimpleNamespace(
            version=selected_version,
            metadata={"Requires-Python": fixture_requires_python},
        ),
    }

    def distribution(name: str) -> SimpleNamespace:
        if name == sync.FIXTURE_DISTRIBUTION and fixture_missing:
            raise sync.metadata.PackageNotFoundError(name)
        if name not in distributions:
            pytest.fail(f"unexpected distribution lookup for {name}")
        return distributions[name]

    monkeypatch.setattr(sync.metadata, "distribution", distribution)
    monkeypatch.setattr(sync, "ensure_legacy_fixture_absent", lambda: None)
    monkeypatch.setattr(
        sync,
        "components_root_for_ha",
        lambda: pytest.fail(
            "component manifests must not be read after a prerequisite failure"
        ),
    )

    result = sync.main(
        [
            "--sync",
            "--ha-version",
            selected_version,
            "--requirements",
            str(requirements),
        ]
    )

    assert result == 1
    captured = capsys.readouterr()
    error = captured.err
    for expected in error_parts:
        assert expected in error
    assert "Synchronized HA" not in captured.out
    assert {
        path: (tmp_path / path).read_bytes() for path in baseline.UPGRADE_PATHS
    } == protected_before


def test_incompatible_runner_python_reports_package_and_supported_range() -> None:
    with pytest.raises(
        sync.SyncError,
        match=r"homeassistant==2026\.10\.4 requires Python >=3\.12,<3\.14; runner is using Python 3\.14\.1",
    ):
        sync.validate_python_compatibility(
            "homeassistant",
            "2026.10.4",
            ">=3.12,<3.14",
            python_version="3.14.1",
        )


def test_compatible_runner_python_accepts_declared_package_metadata() -> None:
    sync.validate_python_compatibility(
        "homeassistant", "2026.10.4", ">=3.12,<3.15", python_version="3.14.1"
    )


def test_missing_component_manifest_is_a_named_generation_blocker(
    tmp_path: Path,
) -> None:
    (tmp_path / "bluetooth").mkdir()
    (tmp_path / "esphome").mkdir()
    (tmp_path / "usb").mkdir()
    for component in ("bluetooth", "esphome"):
        (tmp_path / component / "manifest.json").write_text(
            f'{{"domain": "{component}", "requirements": []}}\n',
            encoding="utf-8",
        )

    with pytest.raises(sync.SyncError, match="cannot read HA usb manifest"):
        sync.expected_stack(tmp_path, ha_version="2026.11.3")


def test_sync_cli_leaves_inputs_unchanged_when_manifest_data_is_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    requirements = tmp_path / "requirements_test.txt"
    original = _requirements_text(_expected("old", ha_version="2026.10.4"))
    requirements.write_text(original, encoding="utf-8")
    _write_support_tree(tmp_path, "2026.10.4", minimum_version="2026.10.4")
    support_before = baseline.read_support_texts(tmp_path)
    components = tmp_path / "components"
    for component in ("bluetooth", "esphome"):
        path = components / component / "manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f'{{"domain": "{component}", "requirements": []}}\n',
            encoding="utf-8",
        )
    versions = {
        sync.HA_DISTRIBUTION: "2026.11.3",
        sync.FIXTURE_DISTRIBUTION: "2026.11.3",
    }
    monkeypatch.setattr(sync, "installed_version", lambda name: versions[name])
    monkeypatch.setattr(sync, "ensure_legacy_fixture_absent", lambda: None)
    monkeypatch.setattr(sync, "components_root_for_ha", lambda: components)

    result = sync.main(
        [
            "--sync",
            "--ha-version",
            "2026.11.3",
            "--requirements",
            str(requirements),
        ]
    )

    assert result == 1
    assert requirements.read_text(encoding="utf-8") == original
    assert baseline.read_support_texts(tmp_path) == support_before
    assert "cannot read HA usb manifest" in capsys.readouterr().err
