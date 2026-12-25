"""Named local check catalog for change-aware validation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Check:
    """One named local validation command."""

    name: str
    command: tuple[str, ...]
    reason: str
    env: tuple[tuple[str, str], ...] = ()
    cleanup_paths: tuple[str, ...] = ()


CHECKS: dict[str, Check] = {
    "pre-commit-all": Check(
        "pre-commit-all",
        ("pre-commit", "run", "--all-files"),
        "global hooks and budgets",
    ),
    "pre-commit-changed": Check(
        "pre-commit-changed",
        ("pre-commit", "run", "--files"),
        "hooks for changed existing files",
    ),
    "markdown": Check(
        "markdown",
        (
            "python",
            "-m",
            "scripts.repository.quality.validate_markdown_contracts",
        ),
        "local links, headings, and documentation contracts",
    ),
    "readiness-contract": Check(
        "readiness-contract",
        (
            "python",
            "-m",
            "scripts.repository.quality.validate_markdown_contracts",
            "--readiness",
        ),
        "docs/quality.md readiness table contract",
    ),
    "support-baseline": Check(
        "support-baseline",
        ("python", "scripts/sync_ha_test_deps.py", "--support-only"),
        "managed Home Assistant support declarations in affected documents",
        (("PYTHONDONTWRITEBYTECODE", "1"),),
    ),
    "translation": Check(
        "translation",
        (
            "python",
            "-m",
            "scripts.repository.quality.validate_repository",
            "--translations-only",
        ),
        "reference and community translation contracts",
    ),
    "ruff-changed": Check(
        "ruff-changed", ("ruff", "check"), "lint changed Python files"
    ),
    "format-changed": Check(
        "format-changed", ("ruff", "format", "--check"), "format changed Python files"
    ),
    "mypy": Check("mypy", ("mypy",), "repository type checks"),
    "mypy-changed": Check("mypy-changed", ("mypy",), "Mypy changed Python files"),
    "pylint": Check(
        "pylint",
        (
            "pylint",
            "--errors-only",
            "--recursive=y",
            "custom_components",
            "scripts",
            "tests",
        ),
        "repository pylint errors",
        (("PYTHONPATH", "."),),
    ),
    "pylint-changed": Check(
        "pylint-changed",
        ("pylint", "--errors-only"),
        "Pylint changed Python files",
        (("PYTHONPATH", "."),),
    ),
    "actionlint": Check(
        "actionlint", ("actionlint",), "pinned Actions-aware workflow validation"
    ),
    "workflow-contracts": Check(
        "workflow-contracts",
        ("python", "scripts/validate_repository.py"),
        "existing repository workflow contracts",
    ),
    "workflow-tests": Check(
        "workflow-tests",
        ("pytest",),
        "tests for the affected workflow automation",
        (("USE_REAL_HOMEASSISTANT", "0"), ("PYTHONDONTWRITEBYTECODE", "1")),
    ),
    "automation-tests": Check(
        "automation-tests",
        ("pytest",),
        "tests for affected repository automation",
        (("USE_REAL_HOMEASSISTANT", "0"), ("PYTHONDONTWRITEBYTECODE", "1")),
    ),
    "documentation-tests": Check(
        "documentation-tests",
        ("pytest",),
        "tests for explicitly mapped document consumers",
        (("USE_REAL_HOMEASSISTANT", "0"), ("PYTHONDONTWRITEBYTECODE", "1")),
    ),
    "test-related": Check(
        "test-related",
        ("pytest",),
        "changed tests and mapped suite",
        (("USE_REAL_HOMEASSISTANT", "0"), ("PYTHONDONTWRITEBYTECODE", "1")),
    ),
    "test-real-ha": Check(
        "test-real-ha",
        ("pytest",),
        "changed real Home Assistant tests",
        (("USE_REAL_HOMEASSISTANT", "1"), ("PYTHONDONTWRITEBYTECODE", "1")),
        (".pytest-tmp-change-real-ha", ".pytest_cache-change-real-ha"),
    ),
    "ha-fake": Check(
        "ha-fake",
        ("pytest",),
        "related unit tests with fake Home Assistant",
        (("USE_REAL_HOMEASSISTANT", "0"), ("PYTHONDONTWRITEBYTECODE", "1")),
        (".pytest-tmp-change-ha-fake", ".pytest_cache-change-ha-fake"),
    ),
    "ha-real": Check(
        "ha-real",
        ("pytest",),
        "related tests against real Home Assistant",
        (("USE_REAL_HOMEASSISTANT", "1"), ("PYTHONDONTWRITEBYTECODE", "1")),
        (".pytest-tmp-change-ha-real", ".pytest_cache-change-ha-real"),
    ),
    "hil-related": Check(
        "hil-related",
        ("pytest",),
        "affected HIL tests in the fake HA mode",
        (("USE_REAL_HOMEASSISTANT", "0"), ("PYTHONDONTWRITEBYTECODE", "1")),
        (".pytest-tmp-change-hil", ".pytest_cache-change-hil"),
    ),
    "repo": Check(
        "repo",
        (
            "python",
            "scripts/validate_repository.py",
            "--skip-module-size-check",
            "--ha-candidate-checked-separately",
        ),
        "repository contracts; module budgets ran in pre-commit",
        (("PYTHONDONTWRITEBYTECODE", "1"),),
    ),
    "repo-final": Check(
        "repo-final",
        (
            "python",
            "scripts/validate_repository.py",
            "--skip-module-size-check",
            "--ha-candidate-checked-separately",
        ),
        "final source validation after current-session cache cleanup",
        (("PYTHONDONTWRITEBYTECODE", "1"),),
    ),
    "ha-candidate": Check(
        "ha-candidate",
        ("python", "scripts/validate_ha_candidate.py"),
        "HA candidate policy",
    ),
    "resource-fingerprint": Check(
        "resource-fingerprint",
        ("pytest", "tests/hil/capture/test_fingerprint.py"),
        "packaged integration fingerprint limits for distributed assets and notices",
        (("USE_REAL_HOMEASSISTANT", "0"), ("PYTHONDONTWRITEBYTECODE", "1")),
    ),
    "dependency": Check(
        "dependency",
        ("python", "scripts/sync_ha_test_deps.py", "--check"),
        "synchronized HA dependency stack",
        (("PYTHONDONTWRITEBYTECODE", "1"),),
    ),
    "pip-check": Check(
        "pip-check",
        ("uv", "pip", "check", "--python"),
        "installed dependency consistency",
    ),
    "merge-gate": Check(
        "merge-gate",
        (
            "pytest",
            "tests/_merge_gate",
            "--basetemp=.pytest-tmp-merge-gate",
            "-o",
            "cache_dir=.pytest_cache-merge-gate",
        ),
        "merge gate behavioral contracts",
        (("PYTHONDONTWRITEBYTECODE", "1"), ("USE_REAL_HOMEASSISTANT", "0")),
        (".pytest-tmp-merge-gate", ".pytest_cache-merge-gate"),
    ),
    "transaction-safety": Check(
        "transaction-safety",
        (
            "python",
            "-m",
            "scripts.hil",
            "run",
            "--suite",
            "transaction-safety",
            "--simulate",
            "--output-root",
            ".pytest-tmp-transaction-safety",
            "--non-interactive",
        ),
        "synthetic HIL write transaction safety gate",
        (("PYTHONDONTWRITEBYTECODE", "1"),),
        (".pytest-tmp-transaction-safety",),
    ),
    "config-flow": Check(
        "config-flow",
        (
            "pytest",
            "tests/_config_flow",
            "--basetemp=.pytest-tmp-config-flow",
            "-o",
            "cache_dir=.pytest_cache-config-flow",
            "--cov=custom_components.allpowers_ble.config_flow",
            "--cov=custom_components.allpowers_ble._config_flow.options",
            "--cov=custom_components.allpowers_ble._config_flow.reconfigure",
            "--cov=custom_components.allpowers_ble._config_flow.discovery",
            "--cov-branch",
            "--cov-report=term-missing",
            "--cov-report=xml:coverage-config-flow.xml",
            "--junitxml=junit-config-flow.xml",
            "--cov-fail-under=100",
        ),
        "config-flow 100 percent line and branch coverage gate",
        (
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("USE_REAL_HOMEASSISTANT", "0"),
            ("COVERAGE_FILE", ".coverage.config-flow"),
            ("JUNIT_FILE", "junit-config-flow.xml"),
        ),
        (".pytest-tmp-config-flow", ".pytest_cache-config-flow"),
    ),
    "hil-metadata": Check(
        "hil-metadata",
        (
            "python",
            "-m",
            "scripts.hil.qualification_validation",
            "--matrix",
            "tests/hil/qualification_matrix.json",
            "--repo-root",
        ),
        "HIL qualification metadata",
    ),
    "unit-review": Check(
        "unit-review",
        (
            "pytest",
            "tests/hil/review",
            "--basetemp=.pytest-tmp-unit-hil-review",
            "-o",
            "cache_dir=.pytest_cache-unit-hil-review",
            "--cov=custom_components/allpowers_ble",
            "--cov-branch",
            "--cov-fail-under=0",
            "--cov-report=term-missing",
            "--junitxml=junit-hil-review.xml",
            "-n",
            "4",
            "--dist=loadfile",
        ),
        "HIL review unit shard and coverage evidence",
        (
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("USE_REAL_HOMEASSISTANT", "0"),
            ("UNIT_SHARD", "hil-review"),
            ("COVERAGE_FILE", ".coverage.hil-review"),
        ),
        (".pytest-tmp-unit-hil-review", ".pytest_cache-unit-hil-review"),
    ),
    "unit-remaining": Check(
        "unit-remaining",
        (
            "pytest",
            "--ignore=tests/homeassistant",
            "--ignore=tests/hil/review",
            "--basetemp=.pytest-tmp-unit-remaining",
            "-o",
            "cache_dir=.pytest_cache-unit-remaining",
            "--cov=custom_components/allpowers_ble",
            "--cov-branch",
            "--cov-fail-under=0",
            "--cov-report=term-missing",
            "--junitxml=junit-remaining.xml",
            "-n",
            "4",
            "--dist=loadfile",
        ),
        "remaining unit shard and coverage evidence",
        (
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("USE_REAL_HOMEASSISTANT", "0"),
            ("UNIT_SHARD", "remaining"),
            ("COVERAGE_FILE", ".coverage.remaining"),
        ),
        (".pytest-tmp-unit-remaining", ".pytest_cache-unit-remaining"),
    ),
    "real-ha": Check(
        "real-ha",
        (
            "pytest",
            "tests/homeassistant",
            "--basetemp=.pytest-tmp-real-ha",
            "-o",
            "cache_dir=.pytest_cache-real-ha",
        ),
        "real Home Assistant lifecycle lane",
        (("PYTHONDONTWRITEBYTECODE", "1"), ("USE_REAL_HOMEASSISTANT", "1")),
        (".pytest-tmp-real-ha", ".pytest_cache-real-ha"),
    ),
    "coverage-aggregate": Check(
        "coverage-aggregate",
        (
            "python",
            "-m",
            "scripts.repository.quality.validate_changes",
            "--coverage-aggregate",
        ),
        "combine unit shards and require the repository coverage threshold",
    ),
    "hil-cli": Check(
        "hil-cli",
        (
            "python",
            "-m",
            "scripts.repository.quality.validate_changes",
            "--hil-cli-smoke",
        ),
        "isolated HIL CLI install and help commands",
    ),
    "build-release": Check(
        "build-release",
        ("python", "scripts/build_release.py", "--clean"),
        "build HACS archive",
    ),
    "release-metadata": Check(
        "release-metadata",
        (
            "python",
            "-m",
            "scripts.repository.quality.validate_changes",
            "--release-metadata",
        ),
        "release metadata dry-run and checksum verification",
    ),
    "archive-smoke": Check(
        "archive-smoke",
        (
            "python",
            "scripts/smoke_release_archive.py",
            "--archive",
            "dist/allpowers_ble.zip",
            "--checksum",
            "dist/allpowers_ble.zip.sha256",
        ),
        "installed archive smoke test with real Home Assistant",
        (("PYTHONDONTWRITEBYTECODE", "1"),),
    ),
    "archive-layout": Check(
        "archive-layout",
        ("python", "scripts/validate_repository.py", "--release-archive"),
        "HACS archive layout",
    ),
    "clean": Check(
        "clean",
        ("python", "-m", "scripts.repository.quality.validate_changes", "--clean"),
        "remove generated caches and validate clean tree",
    ),
}

FULL_CHECKS = (
    "dependency",
    "pip-check",
    "pre-commit-all",
    "repo",
    "ha-candidate",
    "mypy",
    "pylint",
    "merge-gate",
    "transaction-safety",
    "config-flow",
    "hil-metadata",
    "hil-cli",
    "unit-review",
    "unit-remaining",
    "coverage-aggregate",
    "real-ha",
    "clean",
    "repo-final",
    "build-release",
    "release-metadata",
    "archive-smoke",
    "archive-layout",
)

FULL_SUBSUMED_NARROW_CHECKS = {
    "translation",
    "repo",
    "readiness-contract",
    "documentation-tests",
    "workflow-tests",
    "automation-tests",
    "test-related",
    "test-real-ha",
    "ha-fake",
    "ha-real",
    "hil-related",
    "resource-fingerprint",
}
CONSUMER_TEST_CHECKS = {
    "workflow-tests",
    "automation-tests",
    "documentation-tests",
    "resource-fingerprint",
}


def full_check_names(
    full_names: Sequence[str], narrow_names: Sequence[str], check_order: Sequence[str]
) -> tuple[str, ...]:
    """Append applicable narrow checks to the intact FULL sequence."""
    extras = {name for name in narrow_names if name not in FULL_SUBSUMED_NARROW_CHECKS}
    order = {name: index for index, name in enumerate(check_order)}
    ordered_full = list(full_names)
    if "pre-commit-changed" in extras:
        index = ordered_full.index("pre-commit-all") + 1
        ordered_full.insert(index, "pre-commit-changed")
        extras.remove("pre-commit-changed")
    return tuple(dict.fromkeys((*ordered_full, *sorted(extras, key=order.__getitem__))))


def deduplicate_consumer_test_checks(checks: Sequence[Check]) -> tuple[Check, ...]:
    """Keep a mapped test path in only its first ordered pytest invocation."""
    seen: set[str] = set()
    result: list[Check] = []
    for check in checks:
        if check.name not in CONSUMER_TEST_CHECKS:
            result.append(check)
            continue
        boundary = next(
            index
            for index, value in enumerate(check.command)
            if value.startswith("--basetemp=")
        )
        candidates = check.command[1:boundary]
        unique = tuple(path for path in candidates if path not in seen)
        seen.update(candidates)
        if unique:
            result.append(
                Check(
                    check.name,
                    (check.command[0], *unique, *check.command[boundary:]),
                    check.reason,
                    check.env,
                    check.cleanup_paths,
                )
            )
    return tuple(result)


PROFILE_CHECKS = {
    "DOCS": ("pre-commit-changed", "markdown"),
    "RESOURCE": ("pre-commit-changed", "repo"),
    "TRANSLATION": ("pre-commit-changed", "translation"),
    "WORKFLOW": (
        "pre-commit-changed",
        "actionlint",
        "workflow-contracts",
        "workflow-tests",
    ),
    "AUTOMATION": (
        "pre-commit-changed",
        "ruff-changed",
        "format-changed",
        "mypy-changed",
        "pylint-changed",
        "automation-tests",
        "workflow-contracts",
    ),
    "TEST": (
        "pre-commit-changed",
        "ruff-changed",
        "format-changed",
        "test-related",
        "test-real-ha",
    ),
    "HA": (
        "pre-commit-changed",
        "ruff-changed",
        "format-changed",
        "mypy-changed",
        "pylint-changed",
        "ha-fake",
        "ha-real",
    ),
    "HIL": (
        "pre-commit-changed",
        "ruff-changed",
        "format-changed",
        "mypy-changed",
        "pylint-changed",
        "hil-related",
        "hil-metadata",
        "hil-cli",
    ),
}
