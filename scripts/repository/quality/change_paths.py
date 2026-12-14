"""Allowlisted repository path profiles and related workflow test mappings."""

from __future__ import annotations

from pathlib import Path

TRANSLATION_FILES = {
    "custom_components/allpowers_ble/strings.json",
    "custom_components/allpowers_ble/translations/en.json",
    "custom_components/allpowers_ble/translations/es.json",
}
HA_ENTITY_FILES = {
    "custom_components/allpowers_ble/binary_sensor.py",
    "custom_components/allpowers_ble/sensor.py",
}
HA_SUPPORT_DOCS = {
    "README.md",
    "README.es.md",
    "docs/user-guide.md",
    "docs/user-guide.es.md",
    "docs/development.md",
    "docs/compatibility.md",
}
AUTOMATION_FILES = {
    "scripts/generate_pr_body.py",
    "scripts/repository/automation/generate_pr_body.py",
    "scripts/repository/automation/pr_body.py",
}
RELEASE_FILES = {
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "scripts/build_release.py",
    "scripts/smoke_release_archive.py",
    "scripts/check_version.py",
    "scripts/validate_release_metadata.py",
    "scripts/repository/release/build_release.py",
    "scripts/repository/release/check_version.py",
    "scripts/repository/release/smoke_release_archive.py",
    "scripts/repository/release/validate_release_metadata.py",
}
RELEASE_INPUTS = {"LICENSE", "THIRD_PARTY_NOTICES.md"}
REQUIRED_DOCUMENT_PATHS = {
    "README.md",
    "README.es.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "docs/user-guide.md",
    "docs/user-guide.es.md",
}
AUTOMATION_TESTS = {
    ".github/PULL_REQUEST_TEMPLATE.md": (
        "tests/repository/automation/test_pr_body.py",
    ),
    ".github/PULL_REQUEST_TEMPLATE/promotion.md": (
        "tests/repository/automation/test_promote_devel.py",
    ),
    "scripts/repository/automation/generate_pr_body.py": (
        "tests/repository/automation/test_pr_body.py",
    ),
    "scripts/repository/automation/pr_body.py": (
        "tests/repository/automation/test_pr_body.py",
    ),
    "scripts/repository/release/build_release.py": (
        "tests/repository/ci/test_build_release.py",
        "tests/repository/ci/test_release_archive_ci_contract.py",
        "tests/repository/ci/test_smoke_release_archive.py",
    ),
    "scripts/repository/release/check_version.py": (
        "tests/repository/ci/test_release_archive_ci_contract.py",
    ),
    "scripts/repository/release/validate_release_metadata.py": (
        "tests/repository/ci/test_release_archive_ci_contract.py",
    ),
    "scripts/repository/release/smoke_release_archive.py": (
        "tests/repository/ci/test_smoke_release_archive.py",
    ),
    "scripts/build_release.py": (
        "tests/repository/test_compatibility_entrypoints.py",
        "tests/repository/ci/test_build_release.py",
        "tests/repository/ci/test_release_archive_ci_contract.py",
        "tests/repository/ci/test_smoke_release_archive.py",
    ),
    "scripts/smoke_release_archive.py": (
        "tests/repository/test_compatibility_entrypoints.py",
        "tests/repository/ci/test_smoke_release_archive.py",
    ),
    "scripts/validate_release_metadata.py": (
        "tests/repository/test_compatibility_entrypoints.py",
        "tests/repository/ci/test_release_archive_ci_contract.py",
    ),
    "scripts/generate_pr_body.py": (
        "tests/repository/test_compatibility_entrypoints.py",
        "tests/repository/automation/test_pr_body.py",
    ),
    "scripts/check_version.py": (
        "tests/repository/test_compatibility_entrypoints.py",
        "tests/repository/ci/test_release_archive_ci_contract.py",
    ),
    "LICENSE": (
        "tests/repository/ci/test_build_release.py",
        "tests/repository/ci/test_smoke_release_archive.py",
    ),
    "THIRD_PARTY_NOTICES.md": (
        "tests/repository/ci/test_build_release.py",
        "tests/repository/ci/test_smoke_release_archive.py",
    ),
}
WORKFLOW_FILES = {
    ".github/workflows/codeql.yml",
    ".github/workflows/conventional-commits.yml",
    ".github/workflows/dependency-review.yml",
    ".github/workflows/hacs.yml",
    ".github/workflows/hassfest.yml",
    ".github/workflows/merge-gate.yml",
    ".github/workflows/prepare-ha-upgrade.yml",
    ".github/workflows/promote-devel.yml",
    ".github/workflows/pytest-benchmark.yml",
    ".github/workflows/quality-audit.yml",
    ".github/workflows/reconcile-ha-advisories.yml",
    ".github/workflows/release.yml",
    ".github/workflows/sync-main-to-devel.yml",
}
WORKFLOW_TESTS = {
    "promote-devel.yml": ("tests/repository/automation/test_promote_devel.py",),
    "sync-main-to-devel.yml": (
        "tests/repository/automation/test_sync_main_to_devel.py",
    ),
    "prepare-ha-upgrade.yml": (
        "tests/repository/ha_upgrade/test_prepare_ha_upgrade.py",
        "tests/repository/ha_upgrade/test_support_baseline.py",
        "tests/repository/ha_upgrade/test_ha_upgrade_supersession.py",
    ),
    "reconcile-ha-advisories.yml": (
        "tests/repository/ha_upgrade/test_ha_upgrade_publisher_review.py",
    ),
    "release.yml": (
        "tests/repository/ci/test_release_archive_ci_contract.py",
        "tests/repository/ci/test_smoke_release_archive.py",
    ),
    "merge-gate.yml": ("tests/_merge_gate",),
    "quality-audit.yml": ("tests/repository/quality/test_quality_audit.py",),
    "pytest-benchmark.yml": ("tests/repository/ci/test_pytest_benchmark_contract.py",),
}
WORKFLOW_TESTS_NOT_APPLICABLE = {
    "codeql.yml",
    "conventional-commits.yml",
    "dependency-review.yml",
    "hacs.yml",
    "hassfest.yml",
}
HIL_FILES = {"scripts/hil/console_interaction.py", "tests/hil/cli/conftest.py"}
LOCAL_TEST_SUPPORT = {
    "tests/homeassistant/_lifecycle/conftest.py",
    "tests/_config_flow/support.py",
}
DOCUMENT_TESTS = {
    "CONTRIBUTING.md": ("tests/repository/quality/test_pylint_policy.py",),
    "docs/development.md": ("tests/repository/quality/test_pylint_policy.py",),
    "docs/quality.md": ("tests/repository/quality/test_markdown_contracts.py",),
}
PROFILE_TESTS = {
    "resource-fingerprint": ("tests/hil/capture/test_fingerprint.py",),
}
HIL_TESTS = {
    "scripts/hil/console_interaction.py": ("tests/hil/cli/test_onboarding.py",),
    "tests/hil/cli/conftest.py": ("tests/hil/cli",),
    "tests/homeassistant/_lifecycle/conftest.py": ("tests/homeassistant",),
    "tests/_config_flow/support.py": ("tests/_config_flow",),
}
PROFILE_ORDER = (
    "DOCS",
    "RESOURCE",
    "TRANSLATION",
    "WORKFLOW",
    "AUTOMATION",
    "TEST",
    "HA",
    "HIL",
)
CHECK_ORDER = (
    "pre-commit-changed",
    "ruff-changed",
    "format-changed",
    "mypy-changed",
    "pylint-changed",
    "markdown",
    "support-baseline",
    "documentation-tests",
    "readiness-contract",
    "translation",
    "actionlint",
    "workflow-contracts",
    "repo",
    "resource-fingerprint",
    "mypy",
    "pylint",
    "workflow-tests",
    "automation-tests",
    "test-related",
    "test-real-ha",
    "ha-fake",
    "ha-real",
    "hil-related",
    "hil-metadata",
    "hil-cli",
    "config-flow",
    "build-release",
    "release-metadata",
    "archive-smoke",
    "archive-layout",
)


def classify_path(path: str) -> str:
    """Classify reviewed consumer paths before conservative fallbacks."""
    normalized = path.replace("\\", "/")
    fixed_profile = _fixed_profile(normalized)
    if fixed_profile is not None:
        return fixed_profile
    if _is_resource_path(normalized):
        return "RESOURCE"
    if normalized.startswith("tests/hil/fixtures/") and normalized.endswith(".md"):
        return "HIL"
    if _is_ordinary_markdown(normalized):
        return "DOCS"
    if normalized.startswith(".github/workflows/") and normalized.endswith(
        (".yml", ".yaml")
    ):
        if normalized.endswith("ci.yml"):
            return "FULL"
        return "WORKFLOW" if normalized in WORKFLOW_FILES else "FULL"
    if normalized.startswith("tests/") and normalized.endswith(".py"):
        return _classify_test(normalized)
    if normalized.startswith(
        "custom_components/allpowers_ble/"
    ) and normalized.endswith(".py"):
        return _classify_integration_source(normalized)
    if normalized.startswith("scripts/") and normalized.endswith(".py"):
        if normalized in AUTOMATION_FILES or normalized in RELEASE_FILES:
            return "AUTOMATION"
        return "FULL"
    return "FULL"


def _fixed_profile(path: str) -> str | None:
    """Return an explicit path profile before directory-based fallbacks."""
    if path == ".github/PULL_REQUEST_TEMPLATE.md":
        return "AUTOMATION"
    if path == ".github/PULL_REQUEST_TEMPLATE/promotion.md":
        return "AUTOMATION"
    if path == "CHANGELOG.md":
        return "FULL"
    if path in RELEASE_INPUTS:
        return "AUTOMATION"
    if path in TRANSLATION_FILES:
        return "TRANSLATION"
    if path in HIL_FILES:
        return "HIL"
    if path in LOCAL_TEST_SUPPORT:
        return "TEST"
    if path == "scripts/hil/console_interaction.py":
        return "HIL"
    return None


def _classify_test(path: str) -> str:
    """Classify test modules while keeping support paths conservative."""
    if (
        Path(path).name == "conftest.py"
        or Path(path).name == "__init__.py"
        or "/fixtures/" in path
        or "/support/" in path
        or not Path(path).name.startswith("test_")
    ):
        return "FULL"
    return "TEST"


def _classify_integration_source(path: str) -> str:
    """Classify HA source changes, retaining full coverage for write surfaces."""
    if any(
        path.startswith(prefix)
        for prefix in (
            "custom_components/allpowers_ble/protocol/",
            "custom_components/allpowers_ble/device_client/",
            "custom_components/allpowers_ble/transport/",
        )
    ):
        return "FULL"
    return "HA" if path in HA_ENTITY_FILES else "FULL"


def _is_resource_path(path: str) -> bool:
    if path == "branding/assets-manifest.json":
        return True
    return path.endswith(".png") and path.startswith(
        (
            "branding/source/",
            "branding/assets/",
            "docs/assets/branding/",
            "custom_components/allpowers_ble/brand/",
        )
    )


def _is_ordinary_markdown(path: str) -> bool:
    return path.endswith(".md") and (
        path.count("/") == 0
        or path.startswith(("docs/", ".github/", "branding/", "tests/fixtures/"))
    )


def related_test_candidates(profile: str, paths: tuple[str, ...]) -> set[str]:
    """Resolve explicit consumer maps and inferred test suites for a profile."""
    candidates = set(PROFILE_TESTS.get(profile, ()))
    candidates.update(_explicit_test_candidates(profile, paths))
    for path in paths:
        candidates.update(_inferred_test_suites(profile, path))
    return candidates


def _explicit_test_candidates(profile: str, paths: tuple[str, ...]) -> set[str]:
    """Resolve consumer-specific workflow, automation, docs, and HIL maps."""
    candidates: set[str] = set()
    if profile == "workflow-tests":
        for path in paths:
            if not path.startswith(".github/workflows/") or not path.endswith(
                (".yml", ".yaml")
            ):
                continue
            name = Path(path).name
            if name in WORKFLOW_TESTS_NOT_APPLICABLE:
                continue
            mapped = WORKFLOW_TESTS.get(name)
            if not mapped:
                raise ValueError(f"required test mapping missing for workflow {path}")
            candidates.update(mapped)
    elif profile == "automation-tests":
        for path in paths:
            if path not in {
                ".github/PULL_REQUEST_TEMPLATE.md",
                ".github/PULL_REQUEST_TEMPLATE/promotion.md",
            } and path not in (AUTOMATION_FILES | RELEASE_FILES):
                continue
            mapped = AUTOMATION_TESTS.get(path)
            if not mapped:
                raise ValueError(
                    f"required test mapping missing for automation path {path}"
                )
            candidates.update(mapped)
    elif profile == "documentation-tests":
        for path in paths:
            candidates.update(DOCUMENT_TESTS.get(path, ()))
    elif profile == "hil-related":
        for path in paths:
            candidates.update(HIL_TESTS.get(path, ()))
            if path.startswith("tests/hil/fixtures/"):
                candidates.add("tests/hil/importer/test_archive_integrity.py")
    return candidates


def _inferred_test_suites(profile: str, path: str) -> set[str]:
    """Resolve paths inferred from test, HA, and HIL suite profiles."""
    if (
        profile == "test-related"
        and path.startswith("tests/")
        and not path.startswith(("tests/homeassistant/", "tests/_config_flow/"))
    ):
        return {str(Path(path).parent)}
    if profile == "test-real-ha" and path.startswith("tests/homeassistant/"):
        return {str(Path(path).parent)}
    if profile == "ha-fake":
        return {"tests/_coordinator_entities", "tests/_config_flow"}
    if profile == "ha-real":
        return {"tests/homeassistant"}
    if profile == "hil-related" and path.startswith("tests/hil/fixtures/"):
        return {"tests/hil/importer/test_archive_integrity.py"}
    if profile == "hil-related" and path not in HIL_TESTS:
        return {"tests/hil/cli/test_environment.py"}
    return set()


def workflow_tests_are_inapplicable(paths: tuple[str, ...]) -> bool:
    """Return true only for the explicit workflow allowlist without behavior tests."""
    workflows = tuple(
        Path(path).name
        for path in paths
        if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml"))
    )
    return bool(workflows) and all(
        name in WORKFLOW_TESTS_NOT_APPLICABLE for name in workflows
    )
