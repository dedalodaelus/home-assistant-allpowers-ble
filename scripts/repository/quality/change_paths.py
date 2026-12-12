"""Allowlisted repository path profiles and related workflow test mappings."""

from __future__ import annotations

from pathlib import Path

DOCS_ONLY = {
    "README.md",
    "README.es.md",
    "CONTRIBUTING.md",
    "AGENTS.md",
    "docs/user-guide.md",
    "docs/user-guide.es.md",
    "docs/troubleshooting.md",
    "docs/architecture.md",
    "docs/architecture/README.md",
    "docs/architecture/system-architecture.md",
    "docs/architecture/implementation-architecture.md",
}
TRANSLATION_FILES = {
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
}
AUTOMATION_FILES = {
    "scripts/repository/automation/generate_pr_body.py",
    "scripts/repository/automation/pr_body.py",
}
RELEASE_FILES = {
    "scripts/repository/release/build_release.py",
    "scripts/repository/release/check_version.py",
    "scripts/repository/release/smoke_release_archive.py",
    "scripts/repository/release/validate_release_metadata.py",
}
AUTOMATION_TESTS = {
    ".github/PULL_REQUEST_TEMPLATE.md": (
        "tests/repository/automation/test_pr_body.py",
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
PROFILE_ORDER = (
    "DOCS",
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
    "translation",
    "actionlint",
    "workflow-contracts",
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
    """Classify one repository path using reviewed allowlists first."""
    normalized = path.replace("\\", "/")
    if normalized == ".github/PULL_REQUEST_TEMPLATE.md":
        return "AUTOMATION"
    if normalized in DOCS_ONLY:
        return "DOCS"
    if normalized in TRANSLATION_FILES:
        return "TRANSLATION"
    if normalized.startswith(".github/workflows/") and normalized.endswith(
        (".yml", ".yaml")
    ):
        if normalized.endswith("ci.yml"):
            return "FULL"
        return "WORKFLOW" if normalized in WORKFLOW_FILES else "FULL"
    if normalized.startswith("tests/") and normalized.endswith(".py"):
        if (
            Path(normalized).name == "conftest.py"
            or Path(normalized).name == "__init__.py"
            or "/fixtures/" in normalized
            or "/support/" in normalized
            or not Path(normalized).name.startswith("test_")
        ):
            return "FULL"
        return "TEST"
    if normalized.startswith(
        "custom_components/allpowers_ble/"
    ) and normalized.endswith(".py"):
        if any(
            normalized.startswith(prefix)
            for prefix in (
                "custom_components/allpowers_ble/protocol/",
                "custom_components/allpowers_ble/device_client/",
                "custom_components/allpowers_ble/transport/",
            )
        ):
            return "FULL"
        if normalized in HA_ENTITY_FILES:
            return "HA"
        return "FULL"
    if normalized.startswith("scripts/") and normalized.endswith(".py"):
        if normalized in AUTOMATION_FILES or normalized in RELEASE_FILES:
            return "AUTOMATION"
        return "FULL"
    return "FULL"
