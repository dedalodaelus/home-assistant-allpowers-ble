#!/usr/bin/env python3
"""Validate repository, HACS, translation, brand, and release invariants."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import struct
import sys
import tomllib  # noqa: F401 - re-exported to validation contracts
from typing import TYPE_CHECKING, Any
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]

if TYPE_CHECKING:
    from scripts.check_module_sizes import (
        validate_module_sizes as validate_module_sizes,
    )
DOMAIN = "allpowers_ble"
INTEGRATION_DIR = ROOT / "custom_components" / DOMAIN
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:[-+].+)?$")
REQUIRED_REPOSITORY_FILES = {
    ".github/CODEOWNERS",
    ".github/dependabot.yml",
    ".github/workflows/ci.yml",
    ".github/workflows/hacs.yml",
    ".github/workflows/hassfest.yml",
    ".github/workflows/merge-gate.yml",
    ".github/workflows/promote-devel.yml",
    ".github/workflows/quality-audit.yml",
    ".github/workflows/sync-main-to-devel.yml",
    "scripts/merge_gate.py",
    "scripts/check_architecture.py",
    "scripts/quality_audit/__main__.py",
    "scripts/quality_audit/vulture.toml",
    "tests/test_quality_audit.py",
    "tests/_merge_gate/__init__.py",
    "tests/_merge_gate/test_release_policy.py",
    "tests/_merge_gate/test_workflow_evidence.py",
    "tests/_merge_gate/test_run_attempts.py",
    "tests/_merge_gate/test_gate_entrypoint.py",
    ".github/workflows/prepare-ha-upgrade.yml",
    ".github/workflows/pytest-benchmark.yml",
    ".github/workflows/release.yml",
    ".github/PULL_REQUEST_TEMPLATE/promotion.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "docs/user-guide.md",
    "docs/user-guide.es.md",
    "LICENSE",
    "README.md",
    "SECURITY.md",
    "hacs.json",
    "pyproject.toml",
    "scripts/validate_release_metadata.py",
    "scripts/sync_ha_test_deps.py",
    "scripts/validate_ha_candidate.py",
    "scripts/promote_devel.py",
    "scripts/sync_main_to_devel.py",
    "scripts/promotion_metadata.py",
    "tests/test_promote_devel.py",
    "tests/test_sync_main_to_devel.py",
    "tests/test_sync_ha_test_deps.py",
    "tests/test_validate_ha_candidate.py",
}
REQUIRED_INTEGRATION_FILES = {
    "__init__.py",
    "brand/dark_icon.png",
    "brand/dark_icon@2x.png",
    "brand/icon.png",
    "brand/icon@2x.png",
    "config_flow.py",
    "diagnostics.py",
    "manifest.json",
    "strings.json",
    "translations/en.json",
    "translations/es.json",
}
IGNORED_DIRS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".quality-audit",
    ".venv",
    "dist",
}
REQUIRED_MARKDOWN_HEADINGS = {
    "README.md": {
        "## Features",
        "## Compatibility",
        "## Requirements & installation",
        "## Safety & limitations",
        "## Documentation & support",
    },
    "README.es.md": {
        "## Funciones",
        "## Compatibilidad",
        "## Requisitos e instalación",
        "## Seguridad y limitaciones",
        "## Documentación y soporte",
    },
    "docs/user-guide.md": {
        "## Compatibility",
        "## BLE trust boundary",
        "## Entities",
        "## Safety model",
        "## Runtime options",
        "## Reconfigure entry data",
        "## Home Assistant Repairs",
    },
    "docs/user-guide.es.md": {
        "## Compatibilidad",
        "## Límite de confianza BLE",
        "## Entidades",
        "## Seguridad de las escrituras",
        "## Opciones",
        "## Reconfiguración de la entrada",
        "## Repairs de Home Assistant",
    },
}
MARKDOWN_LINK = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
MARKDOWN_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
QUALITY_CONTRACT_HEADING = "## 1.0 readiness contract"
QUALITY_CADENCE_HEADING = "## Stable release review cadence"
QUALITY_TABLE_COLUMNS = (
    "Criterion",
    "How it is measured",
    "Evidence",
    "Status",
    "Blocking issues",
)
QUALITY_ALLOWED_STATUSES = {"Done", "Blocked", "N/A"}
QUALITY_ISSUE_REFERENCE = re.compile(
    r"(?:#\d+|https://github\.com/[^/\s]+/[^/\s]+/issues/\d+)"
)
DEPENDABOT_TARGET_BRANCH = re.compile(r"^\s*target-branch:\s*(\S+)\s*$", re.MULTILINE)
RELEASE_MAIN_PUSH_BRANCH = re.compile(
    r"^\s*branches:\s*\n\s*-\s*main\s*$", re.MULTILINE
)
RELEASE_MAIN_IF_GUARD = re.compile(
    r"^\s*if:\s*github\.ref\s*==\s*['\"]refs/heads/main['\"]\s*$",
    re.MULTILINE,
)
RELEASE_TAG_TRIGGER = re.compile(r"^\s*tags:\s*$", re.MULTILINE)
RELEASE_TAGGED_JOB = re.compile(r"^\s*tagged-release:\s*$", re.MULTILINE)
RELEASE_METADATA_VALIDATION_STEP = re.compile(r"scripts/validate_release_metadata\.py")
RELEASE_CHECKSUM_ASSET = re.compile(r"dist/allpowers_ble\.zip\.sha256")
BLOCKED_RUFF_IGNORE_RULES = {"ALL"}
BLOCKED_REPO_CODE_GLOBS = {
    "*",
    "custom_components",
    "custom_components.*",
    "scripts",
    "scripts.*",
    "tests",
    "tests.*",
}


def normalize_markdown_anchor(value: str) -> str:
    """Approximate GitHub markdown anchor generation for local checks."""
    normalized = value.strip().lower()
    normalized = re.sub(r"[\\`*_~\[\]().,!?:;\"']", "", normalized)
    normalized = re.sub(r"\s+", "-", normalized)
    return normalized


def heading_set(markdown: str) -> set[str]:
    """Collect normalized heading anchors from markdown content."""
    anchors: set[str] = set()
    for line in markdown.splitlines():
        match = MARKDOWN_HEADING.match(line)
        if match is None:
            continue
        anchors.add(normalize_markdown_anchor(match.group(2)))
    return anchors


def split_link_target(target: str) -> tuple[str, str]:
    """Split markdown link target into path and optional fragment."""
    if "#" not in target:
        return target, ""
    link_path, fragment = target.split("#", 1)
    return link_path, fragment


def load_json(path: Path) -> dict[str, Any]:
    """Load a JSON object or fail with a useful file name."""
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.relative_to(ROOT)}")
    return value


def leaf_paths(value: Any, prefix: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    """Return all JSON leaf paths for translation-key comparisons."""
    if isinstance(value, dict):
        paths: set[tuple[str, ...]] = set()
        for key, child in value.items():
            paths.update(leaf_paths(child, (*prefix, str(key))))
        return paths
    return {prefix}


def png_size(path: Path) -> tuple[int, int]:
    """Read PNG dimensions without an imaging dependency."""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise ValueError(f"Invalid PNG: {path.relative_to(ROOT)}")
    return struct.unpack(">II", data[16:24])


def validate_required_files(errors: list[str]) -> None:
    """Check repository and integration file layout."""
    for relative in sorted(REQUIRED_REPOSITORY_FILES):
        if not (ROOT / relative).is_file():
            errors.append(f"missing repository file: {relative}")
    for relative in sorted(REQUIRED_INTEGRATION_FILES):
        if not (INTEGRATION_DIR / relative).is_file():
            errors.append(f"missing integration file: {relative}")

    component_dirs = sorted(
        path.name
        for path in (ROOT / "custom_components").iterdir()
        if path.is_dir() and path.name != "__pycache__"
    )
    if component_dirs != [DOMAIN]:
        errors.append(
            "custom_components must contain exactly one integration directory; "
            f"found {component_dirs}"
        )


def validate_architecture(errors: list[str], root: Path = ROOT) -> None:
    """Append import-boundary violations from the reusable package checker."""
    from scripts.check_architecture import check_architecture

    errors.extend(violation.format() for violation in check_architecture(root))


def validate_json_contracts(errors: list[str]) -> None:
    """Validate manifest, HACS metadata, and translation parity."""
    try:
        manifest = load_json(INTEGRATION_DIR / "manifest.json")
        hacs = load_json(ROOT / "hacs.json")
        strings = load_json(INTEGRATION_DIR / "strings.json")
        english = load_json(INTEGRATION_DIR / "translations" / "en.json")
        spanish = load_json(INTEGRATION_DIR / "translations" / "es.json")
    except (OSError, ValueError, json.JSONDecodeError) as ex:
        errors.append(f"JSON validation failed: {ex}")
        return

    expected_manifest = {
        "domain": DOMAIN,
        "config_flow": True,
        "integration_type": "device",
        "iot_class": "local_polling",
    }
    for key, expected in expected_manifest.items():
        if manifest.get(key) != expected:
            errors.append(
                f"manifest {key!r} must be {expected!r}; got {manifest.get(key)!r}"
            )
    version = manifest.get("version")
    if not isinstance(version, str) or SEMVER.fullmatch(version) is None:
        errors.append(f"manifest version is not SemVer: {version!r}")
    if manifest.get("requirements") != []:
        errors.append(
            "manifest requirements must stay empty; Core provides BLE libraries"
        )
    if hacs.get("zip_release") is not True:
        errors.append("hacs.json must enable zip_release")
    if hacs.get("filename") != "allpowers_ble.zip":
        errors.append("hacs.json filename must be allpowers_ble.zip")

    reference_paths = leaf_paths(strings)
    for label, translation in (("en", english), ("es", spanish)):
        paths = leaf_paths(translation)
        missing = sorted(reference_paths - paths)
        extra = sorted(paths - reference_paths)
        if missing:
            errors.append(f"{label} translation missing keys: {missing}")
        if extra:
            errors.append(f"{label} translation has extra keys: {extra}")


def validate_brand(errors: list[str]) -> None:
    """Check local Home Assistant brand asset dimensions."""
    expected = {
        INTEGRATION_DIR / "brand" / "dark_icon.png": (256, 256),
        INTEGRATION_DIR / "brand" / "dark_icon@2x.png": (512, 512),
        INTEGRATION_DIR / "brand" / "icon.png": (256, 256),
        INTEGRATION_DIR / "brand" / "icon@2x.png": (512, 512),
    }
    for path, size in expected.items():
        if not path.is_file():
            continue
        try:
            actual = png_size(path)
        except (OSError, ValueError) as ex:
            errors.append(str(ex))
            continue
        if actual != size:
            errors.append(
                f"{path.relative_to(ROOT)} must be {size[0]}x{size[1]}; got {actual}"
            )


def validate_text_files(errors: list[str]) -> None:
    """Reject tabs, trailing whitespace, and non-LF line endings in text files."""
    text_suffixes = {".json", ".md", ".py", ".toml", ".yaml", ".yml"}
    text_names = {
        ".editorconfig",
        ".gitattributes",
        ".gitignore",
        ".yamllint",
        "Makefile",
    }
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(part in IGNORED_DIRS for part in path.parts):
            continue
        if path.suffix not in text_suffixes and path.name not in text_names:
            continue
        data = path.read_bytes()
        relative = path.relative_to(ROOT)
        if b"\r\n" in data or b"\r" in data:
            errors.append(f"non-LF line ending: {relative}")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"non-UTF-8 text file: {relative}")
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if line.endswith((" ", "\t")):
                errors.append(f"trailing whitespace: {relative}:{number}")
            if "\t" in line and path.name != "Makefile":
                errors.append(f"tab character: {relative}:{number}")


def validate_clean_tree(errors: list[str]) -> None:
    """Reject generated caches from the distributable source tree."""
    for path in ROOT.rglob("*"):
        if any(part in IGNORED_DIRS for part in path.parts):
            continue
        if path.name == "__pycache__" or path.suffix in {".pyc", ".pyo"}:
            errors.append(f"generated Python cache present: {path.relative_to(ROOT)}")


def validate_release_if_present(
    errors: list[str], *, require_archive: bool = False
) -> None:
    """Verify the HACS release archive layout when it has been built."""
    archive_path = ROOT / "dist" / "allpowers_ble.zip"
    if not archive_path.is_file():
        if require_archive:
            errors.append("release archive is missing: dist/allpowers_ble.zip")
        return
    with ZipFile(archive_path) as archive:
        names = set(archive.namelist())
    for required in ("__init__.py", "manifest.json", "strings.json", "brand/icon.png"):
        if required not in names:
            errors.append(f"release archive missing {required}")
    if any(name.startswith("custom_components/") for name in names):
        errors.append("release files must be at archive root for HACS zip_release")
    if any("__pycache__" in name or name.endswith((".pyc", ".pyo")) for name in names):
        errors.append("release archive contains Python cache files")


def main(arguments: list[str] | None = None) -> int:
    """Run full validation or one existing runner-specific validation."""
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--clean-tree",
        action="store_true",
        help="check only for generated Python caches after a runner job",
    )
    scope.add_argument(
        "--release-archive",
        action="store_true",
        help="require and validate the built HACS archive layout",
    )
    parser.add_argument(
        "--skip-module-size-check",
        action="store_true",
        help="skip module-size validation when pre-commit already checked it",
    )
    parser.add_argument(
        "--ha-candidate-checked-separately",
        action="store_true",
        help="defer HA candidate checks to the adjacent required validator",
    )
    options = parser.parse_args(arguments)
    errors: list[str] = []
    sys.dont_write_bytecode = True  # The validator rejects caches created by imports.

    if options.clean_tree:
        validate_clean_tree(errors)
        if errors:
            for error in errors:
                print(f"- {error}", file=sys.stderr)
            return 1
        print("Repository cache validation passed")
        return 0

    if options.release_archive:
        validate_release_if_present(errors, require_archive=True)
        if errors:
            for error in errors:
                print(f"- {error}", file=sys.stderr)
            return 1
        print("Release archive layout validation passed")
        return 0

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from scripts.check_module_sizes import (
        validate_module_sizes as validate_module_sizes,
    )
    from scripts.validate_markdown_contracts import (
        validate_markdown_links_and_headings,
        validate_quality_readiness_contract,
    )
    from scripts.validate_workflow_contracts import (
        validate_branch_workflow_contract,
        validate_static_analysis_contract,
    )

    if not options.skip_module_size_check:
        errors.extend(validate_module_sizes(ROOT))
    validate_required_files(errors)
    validate_architecture(errors)
    validate_json_contracts(errors)
    validate_brand(errors)
    validate_text_files(errors)
    validate_clean_tree(errors)
    validate_quality_readiness_contract(errors)
    validate_markdown_links_and_headings(errors)
    validate_branch_workflow_contract(
        errors, validate_ha_candidate=not options.ha_candidate_checked_separately
    )
    validate_static_analysis_contract(errors)
    validate_release_if_present(errors)

    for source in sorted(ROOT.rglob("*.py")):
        if any(part in IGNORED_DIRS for part in source.parts):
            continue
        try:
            compile(
                source.read_text(encoding="utf-8"),
                str(source.relative_to(ROOT)),
                "exec",
                dont_inherit=True,
            )
        except (OSError, SyntaxError, UnicodeDecodeError) as ex:
            errors.append(f"Python syntax validation failed for {source}: {ex}")

    if errors:
        print("Repository validation failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print("Repository validation passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
