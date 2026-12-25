"""Contracts for change-path profiles and existing resource consumers."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.repository.quality import validate_changes as changes
from scripts.repository.quality import validate_repository
from scripts.repository.ha_upgrade.validate_ha_candidate import validate_proposal_update


def test_path_profiles_keep_shared_and_safety_inputs_full() -> None:
    for path in (
        "tests/conftest.py",
        "requirements_test.txt",
        "custom_components/allpowers_ble/manifest.json",
        "scripts/repository/quality/validate_changes.py",
        ".github/workflows/ci.yml",
        "tests/helpers.py",
        "tests/ha_stubs.py",
        "tests/_support/client_state.py",
        "tests/repository/quality/__init__.py",
        "scripts/hil/environment.py",
        "scripts/hil/transaction_safety.py",
        "scripts/promote_devel.py",
        "scripts/sync_main_to_devel.py",
        ".github/dependabot.yml",
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        "custom_components/allpowers_ble/brand/extra.py",
        "branding/assets/extra.json",
    ):
        assert changes.classify_path(path) == "FULL"

    assert changes.classify_path("docs/development.md") == "DOCS"
    assert changes.classify_path(".github/workflows/hacs.yml") == "WORKFLOW"
    assert changes.classify_path("custom_components/allpowers_ble/sensor.py") == "HA"


@pytest.mark.parametrize(
    "path",
    (
        "scripts/check_version.py",
        "scripts/hil/console_interaction.py",
        "scripts/repository/release/build_release.py",
        "scripts/repository/automation/pr_body.py",
        "scripts/new_helper.py",
        "scripts/README.md",
    ),
)
def test_every_scripts_path_selects_full(path: str) -> None:
    assert changes.classify_path(path) == "FULL"


@pytest.mark.parametrize(
    "path",
    (
        "docs/new-guide.md",
        "docs/architecture/decisions/0018-new-decision.md",
        "docs/mutation-audits/new-audit.md",
        "new-root-guide.md",
        "branding/README.md",
        "tests/fixtures/ha_test_deps/README.md",
    ),
)
def test_ordinary_markdown_defaults_to_docs_profile(path: str) -> None:
    assert changes.classify_path(path) == "DOCS"


def test_reviewed_consumer_exceptions_select_their_profiles() -> None:
    assert changes.classify_path("CHANGELOG.md") == "FULL"
    assert changes.classify_path("THIRD_PARTY_NOTICES.md") == "AUTOMATION"
    assert (
        changes.classify_path("custom_components/allpowers_ble/translations/es.json")
        == "TRANSLATION"
    )
    assert changes.classify_path("tests/hil/fixtures/r600-hw03/README.md") == "HIL"
    assert changes.classify_path("branding/assets-manifest.json") == "RESOURCE"
    assert changes.classify_path("docs/assets/branding/readme-banner.png") == (
        "RESOURCE"
    )


@pytest.mark.parametrize(
    "path",
    (
        "docs/assets/home-assistant/experimental-ac-dc-options.png",
        "docs/assets/diagram.jpg",
        "docs/assets/diagram.jpeg",
        "docs/assets/diagram.gif",
        "docs/assets/diagram.svg",
        "docs/assets/diagram.webp",
        "docs/assets/home-assistant/OPTIONS.PNG",
        "docs/assets/photo.JpEg",
        "docs/assets/branding-notes/example.png",
    ),
)
def test_documentation_assets_select_docs_profile(path: str) -> None:
    assert changes.classify_path(path) == "DOCS"


@pytest.mark.parametrize(
    ("name", "profile"),
    (
        ("new.png", "RESOURCE"),
        ("nested/new.png", "RESOURCE"),
        ("new.PNG", "FULL"),
        ("new.jpg", "FULL"),
        ("new.jpeg", "FULL"),
        ("new.gif", "FULL"),
        ("new.svg", "FULL"),
        ("new.webp", "FULL"),
    ),
)
def test_branding_assets_keep_their_classification(name: str, profile: str) -> None:
    assert changes.classify_path(f"docs/assets/branding/{name}") == profile


@pytest.mark.parametrize(
    "path",
    (
        "docs/assets/manual.pdf",
        "docs/assets/clip.mp4",
        "docs/assets/image",
        "docs/assets/image.png.txt",
        "docs/image.png",
        "docs/images/example.png",
        "assets/example.png",
        "Docs/Assets/example.png",
    ),
)
def test_unreviewed_asset_formats_and_locations_stay_full(path: str) -> None:
    assert changes.classify_path(path) == "FULL"


@pytest.mark.parametrize("name", ["en.json", "de.json", "pt-BR.json", "zh-Hans.json"])
def test_top_level_locale_files_select_translation_profile(name: str) -> None:
    path = f"custom_components/allpowers_ble/translations/{name}"
    assert changes.classify_path(path) == "TRANSLATION"


@pytest.mark.parametrize("name", ["sub/de.json", "notes.txt"])
def test_other_translation_directory_paths_stay_full(name: str) -> None:
    path = f"custom_components/allpowers_ble/translations/{name}"
    assert changes.classify_path(path) == "FULL"


def test_dependabot_changes_retain_candidate_policy_in_full_plan() -> None:
    path = ".github/dependabot.yml"
    assert changes.classify_path(path) == "FULL"
    checks = changes._checks_for({"FULL"}, (path,), force_full=True)
    assert "ha-candidate" in {check.name for check in checks}

    valid = (changes.ROOT / path).read_text(encoding="utf-8")
    invalid = valid.replace("interval: monthly", "interval: weekly")
    assert (
        "HA candidate Dependabot updates must run monthly"
        in validate_proposal_update(invalid)
    )
    invalid_limit = valid.replace(
        "open-pull-requests-limit: 1", "open-pull-requests-limit: 5"
    )
    assert (
        "HA candidate Dependabot open-PR limit must be one"
        in validate_proposal_update(invalid_limit)
    )
    assert validate_proposal_update(valid) == []


def test_all_tracked_markdown_has_a_reviewed_non_full_classification() -> None:
    result = subprocess.run(
        ("git", "ls-files", "-z", "--", "*.md"),
        cwd=changes.ROOT,
        capture_output=True,
        check=True,
    )
    paths = tuple(path.decode() for path in result.stdout.split(b"\0") if path)
    unreviewed = {
        path: changes.classify_path(path)
        for path in paths
        if changes.classify_path(path) == "FULL" and path != "CHANGELOG.md"
    }
    assert not unreviewed


def test_local_test_support_maps_to_consumer_suites() -> None:
    hil = changes._checks_for({"HIL"}, ("tests/hil/cli/conftest.py",), force_full=False)
    assert "tests/hil/cli" in next(
        check.command for check in hil if check.name == "hil-related"
    )

    real_ha = changes._checks_for(
        {"TEST"}, ("tests/homeassistant/_lifecycle/conftest.py",), force_full=False
    )
    assert next(check for check in real_ha if check.name == "test-real-ha").command[
        1
    ] == ("tests/homeassistant/_lifecycle")

    config_flow = changes._checks_for(
        {"TEST"}, ("tests/_config_flow/support.py",), force_full=False
    )
    coverage = next(check for check in config_flow if check.name == "config-flow")
    assert coverage.command[1] == "tests/_config_flow"
    assert "--cov-fail-under=100" in coverage.command


def test_mixed_workflow_and_template_plans_run_shared_test_once() -> None:
    paths = (
        ".github/workflows/promote-devel.yml",
        ".github/PULL_REQUEST_TEMPLATE/promotion.md",
    )
    checks = changes._checks_for({"WORKFLOW", "AUTOMATION"}, paths, force_full=False)
    mapped = "tests/repository/automation/test_promote_devel.py"
    commands = [check.command for check in checks]
    assert sum(command.count(mapped) for command in commands) == 1
    assert not any(check.name == "documentation-tests" for check in checks)
    assert changes.classify_path(paths[1]) == "AUTOMATION"


def test_resource_and_release_notice_profiles_select_real_consumers() -> None:
    resources = changes._checks_for(
        {"RESOURCE"},
        ("branding/assets-manifest.json", "docs/assets/branding/readme-banner.png"),
        force_full=False,
    )
    resource_names = {check.name for check in resources}
    assert resource_names == {
        "pre-commit-changed",
        "repo",
        "resource-fingerprint",
        "build-release",
        "archive-layout",
    }

    notice = changes._checks_for(
        {"AUTOMATION"}, ("THIRD_PARTY_NOTICES.md",), force_full=False
    )
    notice_names = {check.name for check in notice}
    assert notice_names == {
        "pre-commit-changed",
        "automation-tests",
        "workflow-contracts",
        "resource-fingerprint",
        "build-release",
        "release-metadata",
        "archive-smoke",
        "archive-layout",
    }
    tests = next(check.command for check in notice if check.name == "automation-tests")
    assert "tests/repository/ci/test_build_release.py" in tests
    assert "tests/repository/ci/test_smoke_release_archive.py" in tests
    fingerprint = next(
        check for check in notice if check.name == "resource-fingerprint"
    )
    assert "tests/hil/capture/test_fingerprint.py" in fingerprint.command


def test_parallel_plan_pytest_artifacts_use_distinct_paths(tmp_path: Path) -> None:
    commands = []
    cleanups = []
    for name in ("first", "second"):
        root = tmp_path / name
        mapped = root / "tests/repository/automation/test_pr_body.py"
        mapped.parent.mkdir(parents=True)
        mapped.write_text("def test_mapping(): pass\n", encoding="utf-8")
        check = next(
            check
            for check in changes._checks_for(
                {"AUTOMATION"},
                (".github/PULL_REQUEST_TEMPLATE.md",),
                force_full=False,
                root=root,
            )
            if check.name == "automation-tests"
        )
        commands.append(check.command)
        cleanups.append(check.cleanup_paths)

    assert commands[0] != commands[1]
    assert cleanups[0] != cleanups[1]
    assert all(
        value.startswith("--basetemp=")
        for command in commands
        for value in command
        if value.startswith("--basetemp=")
    )


def test_brand_asset_contract_rejects_tampering_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_root = changes.ROOT
    manifest_path = tmp_path / "branding/assets-manifest.json"
    manifest_path.parent.mkdir(parents=True)
    shutil.copy2(project_root / "branding/assets-manifest.json", manifest_path)
    for relative in validate_repository.BRAND_ASSETS:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(project_root / relative, target)
    shutil.copytree(
        project_root / "branding/source",
        tmp_path / "branding/source",
    )
    monkeypatch.setattr(validate_repository, "ROOT", tmp_path)
    monkeypatch.setattr(
        validate_repository,
        "INTEGRATION_DIR",
        tmp_path / "custom_components/allpowers_ble",
    )

    errors: list[str] = []
    validate_repository.validate_brand(errors)
    assert errors == []

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["generated_assets"]["docs/assets/branding/readme-banner.png"] = [1, 1]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    errors.clear()
    validate_repository.validate_brand(errors)
    assert any("manifest dimensions" in error for error in errors)

    shutil.copy2(project_root / "branding/assets-manifest.json", manifest_path)
    image = tmp_path / "docs/assets/branding/readme-banner.png"
    original_image = image.read_bytes()
    image.write_bytes(b"not a PNG")
    errors.clear()
    validate_repository.validate_brand(errors)
    assert any("Invalid PNG" in error for error in errors)

    image.write_bytes(original_image)
    errors.clear()
    validate_repository.validate_brand(errors)
    assert errors == []
