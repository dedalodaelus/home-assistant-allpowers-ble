#!/usr/bin/env python3
"""Validate repository, HACS, translation, brand, and release invariants."""

from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[3]

if TYPE_CHECKING:
    from scripts.repository.quality.check_module_sizes import (
        validate_module_sizes as validate_module_sizes,
    )
DOMAIN = "allpowers_ble"
INTEGRATION_DIR = ROOT / "custom_components" / DOMAIN
BRAND_ASSETS = {
    "custom_components/allpowers_ble/brand/icon.png": (256, 256),
    "custom_components/allpowers_ble/brand/icon@2x.png": (512, 512),
    "custom_components/allpowers_ble/brand/logo.png": (640, 256),
    "custom_components/allpowers_ble/brand/logo@2x.png": (1280, 512),
    "custom_components/allpowers_ble/brand/dark_icon.png": (256, 256),
    "custom_components/allpowers_ble/brand/dark_icon@2x.png": (512, 512),
    "docs/assets/branding/readme-banner.png": (1500, 500),
    "docs/assets/branding/social-preview.png": (1280, 640),
}
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:[-+].+)?$")
PLACEHOLDER_PATTERN = re.compile(r"\{([A-Za-z0-9_]+)\}")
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
    "scripts/_shared/git.py",
    "scripts/_shared/github_api.py",
    "scripts/repository/automation/generate_pr_body.py",
    "scripts/repository/automation/pr_body.py",
    "scripts/repository/automation/promote_devel.py",
    "scripts/repository/automation/promotion_metadata.py",
    "scripts/repository/automation/sync_main_to_devel.py",
    "scripts/repository/automation/merge_gate.py",
    "scripts/repository/automation/ha_upgrade_gate.py",
    "scripts/repository/automation/merge_gate_evidence.py",
    "scripts/ha_upgrade/publisher.py",
    "scripts/ha_upgrade/publisher_support.py",
    "scripts/ha_upgrade/publication.py",
    "scripts/ha_upgrade/supersession.py",
    "scripts/repository/ha_upgrade/prepare_ha_upgrade.py",
    "scripts/repository/ha_upgrade/sync_ha_test_deps.py",
    "scripts/repository/ha_upgrade/support_baseline.py",
    "scripts/repository/ha_upgrade/version.py",
    "scripts/repository/ha_upgrade/validate_ha_candidate.py",
    "scripts/repository/release/build_release.py",
    "scripts/repository/release/check_version.py",
    "scripts/repository/release/validate_release_metadata.py",
    "scripts/repository/release/smoke_release_archive.py",
    "scripts/repository/quality/check_architecture.py",
    "scripts/repository/quality/check_module_sizes.py",
    "scripts/repository/quality/validate_repository.py",
    "scripts/repository/quality/validate_markdown_contracts.py",
    "scripts/repository/quality/validate_benchmark_contract.py",
    "scripts/repository/quality/validate_workflow_contracts.py",
    "scripts/repository/quality/validate_toolchain_authority.py",
    "scripts/repository/ci/ci_job_aggregate.py",
    "scripts/repository/devcontainer/devcontainer_doctor.py",
    "scripts/hil/qualification_migration.py",
    "scripts/hil/qualification_validation.py",
    "scripts/quality_audit/vulture.toml",
    "tests/repository/quality/test_quality_audit.py",
    "tests/_merge_gate/__init__.py",
    "tests/_merge_gate/test_release_policy.py",
    "tests/_merge_gate/test_workflow_evidence.py",
    "tests/_merge_gate/test_run_attempts.py",
    "tests/_merge_gate/test_gate_entrypoint.py",
    ".github/workflows/prepare-ha-upgrade.yml",
    ".python-version",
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
    "tests/repository/automation/test_promote_devel.py",
    "tests/repository/automation/test_sync_main_to_devel.py",
    "tests/repository/ha_upgrade/test_sync_ha_test_deps.py",
    "tests/repository/ha_upgrade/test_support_baseline.py",
    "tests/repository/ha_upgrade/test_ha_upgrade_supersession.py",
    "tests/repository/ha_upgrade/test_ha_upgrade_publisher_review.py",
    "tests/repository/ha_upgrade/test_validate_ha_candidate.py",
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


def load_json(path: Path) -> dict[str, Any]:
    """Load a JSON object or fail with a useful file name."""
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.relative_to(ROOT)}")
    return value


def leaf_values(value: Any, prefix: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    """Return JSON leaf values keyed by their translation paths."""
    if isinstance(value, dict):
        leaves: dict[tuple[str, ...], Any] = {}
        for key, child in value.items():
            leaves.update(leaf_values(child, (*prefix, str(key))))
        return leaves
    return {prefix: value}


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
    from scripts.repository.quality.check_architecture import check_architecture

    errors.extend(violation.format() for violation in check_architecture(root))


def validate_json_contracts(errors: list[str]) -> None:
    """Validate manifest, HACS metadata, and translation contracts."""
    try:
        manifest = load_json(INTEGRATION_DIR / "manifest.json")
        hacs = load_json(ROOT / "hacs.json")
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

    _validate_translation_trees(errors)


def _validate_translation_trees(errors: list[str]) -> None:
    """Validate supported locale values, keys, placeholders, and messages."""
    if (INTEGRATION_DIR / "strings.json").exists():
        errors.append(
            "strings.json must not exist; translations/en.json is the English source"
        )
    try:
        english = load_json(INTEGRATION_DIR / "translations" / "en.json")
        spanish = load_json(INTEGRATION_DIR / "translations" / "es.json")
    except (OSError, ValueError, json.JSONDecodeError) as ex:
        errors.append(f"translation JSON validation failed: {ex}")
        return

    locale_leaves: dict[str, dict[tuple[str, ...], Any]] = {}
    for label, translation in (("en", english), ("es", spanish)):
        leaves = leaf_values(translation)
        locale_leaves[label] = leaves
        for path, value in leaves.items():
            if not isinstance(value, str) or not value:
                errors.append(
                    f"{label} translation value at {'.'.join(path)} "
                    "must be a non-empty string"
                )
        _validate_command_exception_messages(translation, label, errors)

    reference = locale_leaves["en"]
    translated = locale_leaves["es"]
    missing = sorted(reference.keys() - translated.keys())
    extra = sorted(translated.keys() - reference.keys())
    if missing:
        errors.append(f"es translation missing keys: {missing}")
    if extra:
        errors.append(f"es translation has extra keys: {extra}")
    for path in sorted(reference.keys() & translated.keys()):
        expected_value = reference[path]
        actual_value = translated[path]
        if not isinstance(expected_value, str) or not isinstance(actual_value, str):
            continue
        expected = sorted(set(PLACEHOLDER_PATTERN.findall(expected_value)))
        actual = sorted(set(PLACEHOLDER_PATTERN.findall(actual_value)))
        if expected != actual:
            errors.append(
                f"es translation placeholders differ at {'.'.join(path)}: "
                f"expected {expected}, got {actual}"
            )


def _validate_command_exception_messages(
    payload: dict[str, Any], label: str, errors: list[str]
) -> None:
    """Keep every command failure localized with a usable message."""
    required = {
        "command_disconnected",
        "command_timeout",
        "command_stale_state",
        "command_unsupported",
        "command_transport",
        "command_unconfirmed",
    }
    exceptions = payload.get("exceptions", {})
    if not isinstance(exceptions, dict):
        errors.append(f"{label} exceptions must be an object")
        return
    for key in sorted(required):
        item = exceptions.get(key)
        if not isinstance(item, dict) or not item.get("message"):
            errors.append(f"{label} exception {key!r} must have a non-empty message")


def validate_translations(errors: list[str]) -> None:
    """Validate translation JSON and key parity without unrelated repository checks."""
    _validate_translation_trees(errors)


def _validate_brand_manifest(errors: list[str]) -> None:
    """Check the generated brand manifest and distributed image dimensions."""
    manifest_path = ROOT / "branding" / "assets-manifest.json"
    try:
        manifest = load_json(manifest_path)
    except (OSError, ValueError, json.JSONDecodeError) as ex:
        errors.append(f"branding asset manifest validation failed: {ex}")
        return
    assets = manifest.get("generated_assets") if isinstance(manifest, dict) else None
    if not isinstance(assets, dict):
        errors.append("branding asset manifest generated_assets must be an object")
        return
    if set(assets) != set(BRAND_ASSETS):
        errors.append(
            "branding asset manifest paths do not match the reviewed asset set"
        )
    for relative, expected_size in BRAND_ASSETS.items():
        path = ROOT / relative
        if not path.is_file():
            errors.append(f"branding asset is missing: {relative}")
            continue
        if assets.get(relative) != list(expected_size):
            errors.append(
                f"branding asset manifest dimensions for {relative} must be "
                f"{list(expected_size)}"
            )
        try:
            actual = png_size(path)
        except (OSError, ValueError) as ex:
            errors.append(str(ex))
            continue
        if actual != expected_size:
            errors.append(
                f"{relative} must be {expected_size[0]}x{expected_size[1]}; got {actual}"
            )


def _validate_brand_source_images(errors: list[str]) -> None:
    """Check source brand images have valid, positive dimensions."""
    for directory in (ROOT / "branding" / "source", ROOT / "branding" / "assets"):
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.png")):
            try:
                width, height = png_size(path)
            except (OSError, ValueError) as ex:
                errors.append(str(ex))
                continue
            if width <= 0 or height <= 0:
                errors.append(f"brand source image has invalid dimensions: {path}")


def validate_brand(errors: list[str]) -> None:
    """Check the generated brand manifest and all distributed image dimensions."""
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

    _validate_brand_manifest(errors)
    _validate_brand_source_images(errors)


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
        for notice in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            try:
                archived_notice = archive.read(notice)
                source_notice = (ROOT / notice).read_bytes()
            except (KeyError, OSError) as ex:
                errors.append(f"release archive could not verify {notice}: {ex}")
                continue
            if archived_notice != source_notice:
                errors.append(
                    f"release archive notice differs from repository: {notice}"
                )
    for required in (
        "__init__.py",
        "manifest.json",
        "translations/en.json",
        "translations/es.json",
        "brand/icon.png",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
    ):
        if required not in names:
            errors.append(f"release archive missing {required}")
    if any(name.startswith("custom_components/") for name in names):
        errors.append("release files must be at archive root for HACS zip_release")
    if any("__pycache__" in name or name.endswith((".pyc", ".pyo")) for name in names):
        errors.append("release archive contains Python cache files")


def main(arguments: list[str] | None = None) -> int:
    """Run full validation or one existing runner-specific validation."""
    global ROOT, INTEGRATION_DIR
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
    scope.add_argument(
        "--translations-only",
        action="store_true",
        help="check translation JSON syntax and key parity only",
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
    parser.add_argument("--root", type=Path, default=ROOT)
    options = parser.parse_args(arguments)
    ROOT = options.root.resolve()
    INTEGRATION_DIR = ROOT / "custom_components" / DOMAIN
    errors: list[str] = []
    sys.dont_write_bytecode = True  # The validator rejects caches created by imports.

    if options.clean_tree or options.translations_only:
        validation = (
            validate_clean_tree if options.clean_tree else validate_translations
        )
        validation(errors)
        if errors:
            for error in errors:
                print(f"- {error}", file=sys.stderr)
            return 1
        result = (
            "Repository cache validation passed"
            if options.clean_tree
            else "Translation validation passed"
        )
        print(result)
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
    from scripts.repository.quality.check_module_sizes import (
        validate_module_sizes as validate_module_sizes,
    )
    from scripts.repository.quality.validate_markdown_contracts import (
        validate_markdown_links_and_headings,
        validate_quality_readiness_contract,
    )
    from scripts.repository.quality.validate_workflow_contracts import (
        validate_branch_workflow_contract,
        validate_static_analysis_contract,
    )
    from scripts.repository.quality.validate_toolchain_authority import (
        validate_toolchain_authority,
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
    validate_toolchain_authority(errors, root=ROOT)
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
