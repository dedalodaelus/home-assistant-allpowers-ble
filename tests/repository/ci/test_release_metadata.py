"""Behavioral coverage for the release metadata and version CLI gates."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from shutil import copyfile

import pytest

from scripts.repository.release import check_version
from scripts.repository.release import validate_release_metadata as metadata
from tests.repository.version_cases import INVALID_SEMVER, VALID_SEMVER

REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST = "custom_components/allpowers_ble/manifest.json"
RELEASE_MANIFEST = ".release-please-manifest.json"
RELEASE_CONFIG = "release-please-config.json"
OTHER_VERSION = "99.98.97"
ZIP_NAME = "allpowers_ble.zip"
ZIP_BYTES = b"release candidate bytes"


@pytest.fixture
def release_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    for constant, relative in (
        ("MANIFEST_PATH", MANIFEST),
        ("RELEASE_PLEASE_MANIFEST_PATH", RELEASE_MANIFEST),
        ("RELEASE_PLEASE_CONFIG_PATH", RELEASE_CONFIG),
        ("CHANGELOG_PATH", "CHANGELOG.md"),
    ):
        destination = tmp_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        copyfile(REPO_ROOT / relative, destination)
        monkeypatch.setattr(metadata, constant, destination)

    dist = tmp_path / "dist"
    dist.mkdir()
    archive = dist / ZIP_NAME
    archive.write_bytes(ZIP_BYTES)
    monkeypatch.setattr(metadata, "ROOT", tmp_path)
    monkeypatch.setattr(metadata, "DEFAULT_ZIP_PATH", archive)
    monkeypatch.setattr(metadata, "DEFAULT_CHECKSUM_PATH", dist / f"{ZIP_NAME}.sha256")
    monkeypatch.setattr(check_version, "ROOT", tmp_path)
    monkeypatch.setattr(check_version, "MANIFEST", tmp_path / MANIFEST)

    version: str = json.loads((tmp_path / MANIFEST).read_text(encoding="utf-8"))[
        "version"
    ]
    monkeypatch.setattr(sys, "argv", ["validate_release_metadata.py", "--tag", version])
    return version


def test_release_metadata_writes_and_verifies_valid_checksum(
    release_version: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "validate_release_metadata.py",
            "--tag",
            release_version,
            "--write-checksum",
            "--verify-checksum",
        ],
    )

    assert metadata.main() == 0

    output = capsys.readouterr()
    digest = hashlib.sha256(ZIP_BYTES).hexdigest()
    assert output.out.splitlines() == [
        f"zip_sha256={digest}",
        "Release metadata validation passed",
    ]
    assert output.err == ""
    assert (
        metadata.DEFAULT_CHECKSUM_PATH.read_bytes()
        == f"{digest}  {ZIP_NAME}\n".encode()
    )


@pytest.mark.parametrize(
    ("tag", "diagnostic"),
    [
        (
            OTHER_VERSION,
            "tag version '99.98.97' does not match manifest version '{version}'",
        ),
        ("v{version}", "release tags must not start with 'v': received 'v{version}'"),
    ],
    ids=["version-mismatch", "v-prefix"],
)
def test_release_metadata_rejects_invalid_tag(
    release_version: str,
    tag: str,
    diagnostic: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["validate_release_metadata.py", "--tag", tag.format(version=release_version)],
    )

    assert metadata.main() == 1
    assert diagnostic.format(version=release_version) in capsys.readouterr().err


@pytest.mark.parametrize(
    ("relative", "keys", "value", "diagnostic"),
    [
        (
            MANIFEST,
            ("version",),
            "invalid",
            "manifest version is not SemVer: 'invalid'",
        ),
        (
            RELEASE_MANIFEST,
            (".",),
            None,
            ".release-please-manifest.json must define a SemVer string for '.'",
        ),
        (
            RELEASE_MANIFEST,
            (".",),
            "invalid",
            ".release-please-manifest.json must define a SemVer string for '.'",
        ),
        (
            RELEASE_MANIFEST,
            (".",),
            OTHER_VERSION,
            "release-please manifest version does not match manifest.json version: "
            "'99.98.97' != '{version}'",
        ),
        (
            RELEASE_CONFIG,
            ("packages",),
            None,
            "release-please-config.json must define a 'packages' object",
        ),
        (
            RELEASE_CONFIG,
            ("packages", "."),
            None,
            "release-please-config.json must define packages['.']",
        ),
        (
            RELEASE_CONFIG,
            ("packages", ".", "include-v-in-tag"),
            True,
            "release-please config must set include-v-in-tag to false",
        ),
        (
            RELEASE_CONFIG,
            ("packages", ".", "extra-files"),
            [],
            "release-please config must sync custom_components/allpowers_ble/manifest.json "
            "version through extra-files",
        ),
    ],
    ids=[
        "manifest-version",
        "missing-release-version",
        "invalid-release-version",
        "mismatched-release-version",
        "missing-packages",
        "missing-root-package",
        "v-tag-config",
        "missing-manifest-sync",
    ],
)
def test_release_metadata_rejects_invalid_json_fields(
    release_version: str,
    tmp_path: Path,
    relative: str,
    keys: tuple[str, ...],
    value: object,
    diagnostic: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / relative
    document = json.loads(path.read_text(encoding="utf-8"))
    parent = document
    for key in keys[:-1]:
        parent = parent[key]
    if value is None:
        del parent[keys[-1]]
    else:
        parent[keys[-1]] = value
    path.write_text(json.dumps(document), encoding="utf-8")

    assert metadata.main() == 1
    assert diagnostic.format(version=release_version) in capsys.readouterr().err


@pytest.mark.parametrize(
    ("prefix", "change", "diagnostic"),
    [
        (
            "## [{version}](",
            "remove",
            "CHANGELOG.md must contain a release heading for the current manifest "
            "version '{version}'",
        ),
        (
            "## [{version}](",
            "compare-target",
            "changelog compare target does not match heading version: '99.98.97' != '{version}'",
        ),
        (
            "[Unreleased]:",
            "remove",
            "CHANGELOG.md must define an [Unreleased] compare link",
        ),
        (
            "[Unreleased]:",
            "compare-base",
            "[Unreleased] compare base does not match current manifest version: "
            "'99.98.97' != '{version}'",
        ),
    ],
    ids=[
        "missing-heading",
        "compare-target",
        "missing-unreleased",
        "strict-unreleased-base",
    ],
)
def test_release_metadata_rejects_invalid_changelog(
    release_version: str,
    prefix: str,
    change: str,
    diagnostic: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    changelog = metadata.CHANGELOG_PATH
    lines = changelog.read_text(encoding="utf-8").splitlines(keepends=True)
    index = next(
        i
        for i, line in enumerate(lines)
        if line.startswith(prefix.format(version=release_version))
    )
    if change == "compare-base":
        link_prefix, _, _ = lines[index].rpartition("/compare/")
        lines[index] = f"{link_prefix}/compare/{OTHER_VERSION}...HEAD\n"
        monkeypatch.setattr(sys, "argv", [*sys.argv, "--strict-unreleased-base"])
    elif change == "compare-target":
        current_suffix = f"...{release_version})"
        assert current_suffix in lines[index]
        lines[index] = lines[index].replace(current_suffix, f"...{OTHER_VERSION})", 1)
    else:
        del lines[index]
    changelog.write_text("".join(lines), encoding="utf-8")

    assert metadata.main() == 1
    assert diagnostic.format(version=release_version) in capsys.readouterr().err


@pytest.mark.parametrize(
    ("zip_exists", "checksum", "diagnostic"),
    [
        (
            False,
            "{digest}  allpowers_ble.zip",
            "release ZIP not found: dist/allpowers_ble.zip",
        ),
        (
            True,
            None,
            "checksum file not found: dist/allpowers_ble.zip.sha256",
        ),
        (
            True,
            "{digest}",
            "checksum file must contain '<sha256>  <filename>': dist/allpowers_ble.zip.sha256",
        ),
        (
            True,
            "{digest}  wrong.zip",
            "checksum filename mismatch: 'wrong.zip' != 'allpowers_ble.zip'",
        ),
        (
            True,
            "{wrong_digest}  allpowers_ble.zip",
            "checksum digest mismatch for release ZIP: '{wrong_digest}' != '{digest}'",
        ),
    ],
    ids=["missing-zip", "missing-checksum", "format", "filename", "digest"],
)
def test_release_metadata_rejects_invalid_checksum(
    release_version: str,
    zip_exists: bool,
    checksum: str | None,
    diagnostic: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    digest = hashlib.sha256(ZIP_BYTES).hexdigest()
    wrong_digest = "0" * 64
    expected_values = {"digest": digest, "wrong_digest": wrong_digest}
    if checksum is not None:
        metadata.DEFAULT_CHECKSUM_PATH.write_text(
            checksum.format(**expected_values) + "\n", encoding="utf-8"
        )
    if not zip_exists:
        metadata.DEFAULT_ZIP_PATH.unlink()
    monkeypatch.setattr(
        sys,
        "argv",
        ["validate_release_metadata.py", "--tag", release_version, "--verify-checksum"],
    )

    assert metadata.main() == 1
    assert diagnostic.format(**expected_values) in capsys.readouterr().err


@pytest.mark.parametrize("relative", [MANIFEST, RELEASE_MANIFEST, RELEASE_CONFIG])
def test_release_metadata_reports_malformed_json(
    release_version: str,
    tmp_path: Path,
    relative: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / relative).write_text("{", encoding="utf-8")

    assert metadata.main() == 1
    assert capsys.readouterr().err.splitlines() == [
        "Release metadata validation failed:",
        "- Expecting property name enclosed in double quotes: line 1 column 2 (char 1)",
    ]


def test_release_metadata_reports_both_independent_errors(
    release_version: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["validate_release_metadata.py", "--tag", OTHER_VERSION, "--verify-checksum"],
    )

    assert metadata.main() == 1

    errors = capsys.readouterr().err.splitlines()
    assert (
        f"- tag version '99.98.97' does not match manifest version '{release_version}'"
        in errors
    )
    assert "- checksum file not found: dist/allpowers_ble.zip.sha256" in errors


@pytest.mark.parametrize(
    ("tag", "invalid_version", "diagnostic"),
    [
        (
            "v{version}",
            False,
            "release tags must not start with 'v': received 'v{version}'",
        ),
        ("{version}", True, "manifest version is not SemVer: invalid"),
    ],
    ids=["v-prefix", "manifest-version"],
)
def test_check_version_rejects_invalid_input(
    release_version: str,
    tag: str,
    invalid_version: bool,
    diagnostic: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if invalid_version:
        manifest = json.loads(check_version.MANIFEST.read_text(encoding="utf-8"))
        manifest["version"] = "invalid"
        check_version.MANIFEST.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["check_version.py", tag.format(version=release_version)]
    )

    # Python writes a string SystemExit code to stderr and exits with status 1.
    with pytest.raises(SystemExit) as error:
        check_version.main()

    assert error.value.code == diagnostic.format(version=release_version)
    assert capsys.readouterr().out == ""


def test_check_version_accepts_matching_tag(
    release_version: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "argv", ["check_version.py", release_version])

    assert check_version.main() == 0

    output = capsys.readouterr()
    assert output.out == f"version={release_version}\n"
    assert output.err == ""


@pytest.mark.parametrize("version", VALID_SEMVER)
def test_release_entrypoints_accept_semver_versions(
    release_version: str,
    version: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest_path = check_version.MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["version"] = version
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    release_manifest = json.loads(
        metadata.RELEASE_PLEASE_MANIFEST_PATH.read_text(encoding="utf-8")
    )
    release_manifest["."] = version
    metadata.RELEASE_PLEASE_MANIFEST_PATH.write_text(
        json.dumps(release_manifest), encoding="utf-8"
    )
    changelog = metadata.CHANGELOG_PATH.read_text(encoding="utf-8")
    changelog = changelog.replace(
        f"## [{release_version}](", f"## [{version}](", 1
    ).replace(f"...{release_version})", f"...{version})", 1)
    changelog = changelog.replace(
        f"/compare/{release_version}...HEAD", f"/compare/{version}...HEAD", 1
    )
    metadata.CHANGELOG_PATH.write_text(changelog, encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["check_version.py", version])
    assert check_version.main() == 0
    monkeypatch.setattr(sys, "argv", ["validate_release_metadata.py", "--tag", version])
    assert metadata.main() == 0
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("version", INVALID_SEMVER)
def test_release_entrypoints_reject_non_semver_versions(
    release_version: str,
    version: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest_path = check_version.MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["version"] = version
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["check_version.py", version])
    with pytest.raises(SystemExit, match="manifest version is not SemVer"):
        check_version.main()
    monkeypatch.setattr(sys, "argv", ["validate_release_metadata.py", "--tag", version])
    assert metadata.main() == 1
    assert f"manifest version is not SemVer: {version!r}" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("relative", "value", "diagnostic"),
    [
        (
            RELEASE_MANIFEST,
            "1.4.0-rc.01",
            ".release-please-manifest.json must define a SemVer string for '.'",
        ),
        (
            RELEASE_MANIFEST,
            "1.4.0-rc.1+build.5",
            "release-please manifest version does not match manifest.json version",
        ),
    ],
)
def test_release_metadata_validates_release_manifest_semver_and_identity(
    release_version: str,
    relative: str,
    value: str,
    diagnostic: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = metadata.ROOT / relative
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["."] = value
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert metadata.main() == 1
    assert diagnostic in capsys.readouterr().err


def test_release_metadata_compare_target_uses_exact_build_identity(
    release_version: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest_path = check_version.MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["version"] = "1.4.0+build.1"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    release_path = metadata.RELEASE_PLEASE_MANIFEST_PATH
    release_manifest = json.loads(release_path.read_text(encoding="utf-8"))
    release_manifest["."] = "1.4.0+build.1"
    release_path.write_text(json.dumps(release_manifest), encoding="utf-8")
    changelog = metadata.CHANGELOG_PATH
    contents = changelog.read_text(encoding="utf-8")
    current_heading = f"## [{release_version}]"
    index = contents.index(current_heading)
    line_end = contents.index("\n", index)
    line = contents[index:line_end]
    line = line.replace(release_version, "1.4.0+build.1", 1).replace(
        f"...{release_version}", "...1.4.0+build.2", 1
    )
    contents = contents[:index] + line + contents[line_end:]
    contents = contents.replace(
        f"/compare/{release_version}...HEAD",
        "/compare/1.4.0+build.1...HEAD",
        1,
    )
    changelog.write_text(contents, encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["validate_release_metadata.py", "--tag", "1.4.0+build.1"]
    )

    assert metadata.main() == 1
    assert "changelog compare target does not match heading version" in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize("bad_version", ["1.4.0-beta_test", "1.4.0-\u0661"])
def test_release_metadata_reports_malformed_historical_heading(
    release_version: str,
    bad_version: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    changelog = metadata.CHANGELOG_PATH
    contents = changelog.read_text(encoding="utf-8")
    contents += (
        f"\n## [{bad_version}](https://github.com/example/repo/compare/"
        f"1.3.0...{bad_version}) (2025-01-01)\n"
    )
    changelog.write_text(contents, encoding="utf-8")

    assert metadata.main() == 1
    assert f"changelog heading version is not SemVer: {bad_version!r}" in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize(
    ("link_prefix", "bad_version", "diagnostic"),
    [
        (
            "## [{version}]",
            "1.3.0-beta_test",
            "changelog compare base is not SemVer for heading",
        ),
        (
            "[Unreleased]:",
            "1.3.0-\u0661",
            "[Unreleased] compare base is not SemVer",
        ),
    ],
)
def test_release_metadata_rejects_non_semver_changelog_bases(
    release_version: str,
    link_prefix: str,
    bad_version: str,
    diagnostic: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    changelog = metadata.CHANGELOG_PATH
    lines = changelog.read_text(encoding="utf-8").splitlines()
    index = next(
        i
        for i, line in enumerate(lines)
        if line.startswith(link_prefix.format(version=release_version))
    )
    prefix, _, comparison = lines[index].partition("/compare/")
    _, _, suffix = comparison.partition("...")
    lines[index] = f"{prefix}/compare/{bad_version}...{suffix}"
    changelog.write_text("\n".join(lines) + "\n", encoding="utf-8")

    assert metadata.main() == 1
    assert diagnostic in capsys.readouterr().err


def test_check_version_keeps_build_metadata_in_tag_identity(
    release_version: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest_path = check_version.MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["version"] = "1.4.0+build.1"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["check_version.py", "1.4.0+build.2"])

    with pytest.raises(SystemExit) as error:
        check_version.main()
    assert error.value.code == (
        "tag version '1.4.0+build.2' does not match manifest version '1.4.0+build.1'"
    )
