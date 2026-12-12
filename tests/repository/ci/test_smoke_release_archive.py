"""Unit coverage for release smoke archive verification and extraction safety."""

from __future__ import annotations

import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
import scripts.repository.release.smoke_release_archive as release_smoke
from scripts.repository.release.smoke_release_archive import (
    REQUIRED_FILES,
    _validate_member_names,
    extract_archive,
    make_missing_module_archive,
    validate_archive,
    write_checksum,
)


def _write_candidate(
    path: Path,
    *,
    files: set[str] | None = None,
    overrides: dict[str, bytes] | None = None,
) -> None:
    names = REQUIRED_FILES if files is None else files
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for name in sorted(names):
            content = (overrides or {}).get(name)
            if content is None and name in release_smoke.NOTICE_FILES:
                content = (release_smoke.ROOT / name).read_bytes()
            archive.writestr(
                name, content if content is not None else f"contents:{name}"
            )
        archive.writestr("brand/icon.png", b"icon")


def test_candidate_checksum_and_required_smoke_paths_are_verified(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "allpowers_ble.zip"
    checksum = tmp_path / "allpowers_ble.zip.sha256"
    _write_candidate(archive)
    write_checksum(archive, checksum)

    names = validate_archive(archive, checksum)

    assert "device_client/core.py" in names
    assert "hil/__init__.py" in names


@pytest.mark.parametrize("missing", ["LICENSE", "THIRD_PARTY_NOTICES.md"])
def test_missing_notice_is_rejected(tmp_path: Path, missing: str) -> None:
    archive = tmp_path / "allpowers_ble.zip"
    checksum = tmp_path / "allpowers_ble.zip.sha256"
    _write_candidate(archive, files=REQUIRED_FILES - {missing})
    write_checksum(archive, checksum)

    with pytest.raises(ValueError, match="missing required smoke files"):
        validate_archive(archive, checksum)


@pytest.mark.parametrize("altered", ["LICENSE", "THIRD_PARTY_NOTICES.md"])
def test_altered_notice_is_rejected(tmp_path: Path, altered: str) -> None:
    archive = tmp_path / "allpowers_ble.zip"
    checksum = tmp_path / "allpowers_ble.zip.sha256"
    _write_candidate(archive, overrides={altered: b"altered legal notice"})
    write_checksum(archive, checksum)

    with pytest.raises(ValueError, match="notice differs from repository"):
        validate_archive(archive, checksum)


def test_checksum_mismatch_is_rejected(tmp_path: Path) -> None:
    archive = tmp_path / "allpowers_ble.zip"
    checksum = tmp_path / "allpowers_ble.zip.sha256"
    _write_candidate(archive)
    checksum.write_text(f"{'0' * 64}  {archive.name}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="does not match its checksum"):
        validate_archive(archive, checksum)


@pytest.mark.parametrize(
    "name", ["../escape.py", "/absolute.py", "custom_components/x.py"]
)
def test_archive_member_traversal_and_non_root_layout_are_rejected(name: str) -> None:
    with pytest.raises(ValueError, match="unsafe release ZIP member path"):
        _validate_member_names([name])


def test_extraction_rejects_traversal_without_writing_outside(tmp_path: Path) -> None:
    archive = tmp_path / "unsafe.zip"
    destination = tmp_path / "config"
    with ZipFile(archive, "w") as output:
        output.writestr("../escape.py", "unsafe")

    with pytest.raises(ValueError, match="escapes extraction root"):
        extract_archive(archive, destination)

    assert not (tmp_path / "escape.py").exists()


def test_disposable_missing_module_archive_has_valid_layout_and_checksum(
    tmp_path: Path,
) -> None:
    source = tmp_path / "allpowers_ble.zip"
    broken = tmp_path / "broken.zip"
    checksum = tmp_path / "broken.zip.sha256"
    _write_candidate(source)

    make_missing_module_archive(source, broken)
    write_checksum(broken, checksum)

    names = validate_archive(broken, checksum, allow_missing_module=True)

    assert "__init__.py" in names
    assert "manifest.json" in names
    assert "device_client/core.py" not in names
    with pytest.raises(ValueError, match="missing required smoke files"):
        validate_archive(broken, checksum)


def test_checksum_helper_uses_sha256_sidecar_format(tmp_path: Path) -> None:
    archive = tmp_path / "candidate.zip"
    checksum = tmp_path / "candidate.zip.sha256"
    archive.write_bytes(b"candidate")

    write_checksum(archive, checksum)

    assert checksum.read_text(encoding="utf-8") == (
        f"{hashlib.sha256(b'candidate').hexdigest()}  candidate.zip\n"
    )
