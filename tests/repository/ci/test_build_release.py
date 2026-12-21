"""Safety regressions for deterministic release archive construction."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Self
from zipfile import ZipFile as RealZipFile

import pytest
import scripts.repository.release.build_release as release_builder


REQUIRED_SOURCE_FILES = {
    "__init__.py": "integration package",
    "manifest.json": '{"domain":"allpowers_ble"}',
    "translations/en.json": "{}",
    "translations/es.json": "{}",
    "nested/module.py": "VALUE = 1\n",
}
REQUIRED_NOTICE_FILES = {
    "LICENSE": "license notice\n",
    "THIRD_PARTY_NOTICES.md": "third-party notices\n",
}


def _make_source(root: Path, files: dict[str, str] | None = None) -> Path:
    source = root / "custom_components" / "allpowers_ble"
    for name, contents in (files or REQUIRED_SOURCE_FILES).items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
    for name, contents in REQUIRED_NOTICE_FILES.items():
        (root / name).write_text(contents, encoding="utf-8")
    return source


def test_clean_rebuild_preserves_unrelated_files_and_is_deterministic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _make_source(tmp_path)
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    output_dir = tmp_path / "artifacts"
    unrelated = output_dir / "keep" / "sentinel.txt"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("keep me", encoding="utf-8")
    output = output_dir / "candidate.zip"

    archive_path, digest = release_builder.build_release(output, clean=True)
    first_bytes = output.read_bytes()
    repeated_path, repeated_digest = release_builder.build_release(output, clean=True)

    assert archive_path == repeated_path == output
    assert digest == repeated_digest == hashlib.sha256(first_bytes).hexdigest()
    assert output.read_bytes() == first_bytes
    assert unrelated.read_text(encoding="utf-8") == "keep me"
    assert unrelated.parent.is_dir()
    with RealZipFile(output) as archive:
        expected_names = set(REQUIRED_SOURCE_FILES) | set(REQUIRED_NOTICE_FILES)
        assert archive.namelist() == sorted(expected_names)
        for name, contents in REQUIRED_NOTICE_FILES.items():
            assert archive.read(name) == contents.encode()
    assert not list(output_dir.glob(".candidate.zip.*.tmp"))


@pytest.mark.parametrize("clean", [False, True])
def test_changed_input_replaces_archive_and_returns_published_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean: bool
) -> None:
    source = _make_source(tmp_path)
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    output_dir = tmp_path / "artifacts"
    output_dir.mkdir()
    output = output_dir / "candidate.zip"
    sentinel = output_dir / "sentinel.txt"
    sentinel.write_text("keep me", encoding="utf-8")

    _, original_digest = release_builder.build_release(output, clean=True)
    source.joinpath("translations/en.json").write_text(
        '{"changed":true}', encoding="utf-8"
    )
    _, rebuilt_digest = release_builder.build_release(output, clean=clean)
    published_bytes = output.read_bytes()

    assert rebuilt_digest == hashlib.sha256(published_bytes).hexdigest()
    assert rebuilt_digest != original_digest
    with RealZipFile(output) as archive:
        assert archive.read("translations/en.json") == b'{"changed":true}'
    assert sentinel.read_text(encoding="utf-8") == "keep me"
    assert not list(output_dir.glob(".candidate.zip.*.tmp"))


def test_missing_required_input_is_rejected_before_destination_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _make_source(tmp_path, {"__init__.py": "integration package"})
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    output_dir = tmp_path / "artifacts"
    output_dir.mkdir()
    output = output_dir / "candidate.zip"
    output.write_bytes(b"previous valid archive")
    sentinel = output_dir / "sentinel.txt"
    sentinel.write_text("untouched", encoding="utf-8")

    with pytest.raises(RuntimeError, match="missing required files"):
        release_builder.build_release(output, clean=True)

    assert output.read_bytes() == b"previous valid archive"
    assert sentinel.read_text(encoding="utf-8") == "untouched"
    assert sorted(path.name for path in output_dir.iterdir()) == [
        "candidate.zip",
        "sentinel.txt",
    ]


def test_missing_input_does_not_create_output_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _make_source(tmp_path, {"manifest.json": "{}"})
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    output = tmp_path / "not-created" / "candidate.zip"

    with pytest.raises(RuntimeError, match="missing required files"):
        release_builder.build_release(output, clean=True)

    assert not output.parent.exists()


@pytest.mark.parametrize("missing_name", sorted(REQUIRED_NOTICE_FILES))
def test_missing_notice_is_rejected_before_destination_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing_name: str
) -> None:
    source = _make_source(tmp_path)
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    (tmp_path / missing_name).unlink()
    output = tmp_path / "artifacts" / "candidate.zip"
    output.parent.mkdir()
    output.write_bytes(b"previous archive")

    with pytest.raises(RuntimeError, match="missing required file"):
        release_builder.build_release(output, clean=True)

    assert output.read_bytes() == b"previous archive"
    assert not list(output.parent.glob(".candidate.zip.*.tmp"))


@pytest.mark.parametrize("clean", [False, True])
def test_output_inside_integration_source_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean: bool
) -> None:
    source = _make_source(tmp_path)
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    original = (source / "manifest.json").read_bytes()

    with pytest.raises(ValueError, match="outside the integration source tree"):
        release_builder.build_release(source / "candidate.zip", clean=clean)

    assert (source / "manifest.json").read_bytes() == original
    assert not (source / "candidate.zip").exists()


def test_parent_traversal_output_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _make_source(tmp_path)
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    output = source / ".." / "candidate.zip"

    with pytest.raises(ValueError, match="parent traversal"):
        release_builder.build_release(output, clean=True)

    assert not (source.parent / "candidate.zip").exists()


def test_symlink_output_is_rejected_without_touching_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _make_source(tmp_path)
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    target = tmp_path / "outside.zip"
    target.write_bytes(b"preserve target")
    output = tmp_path / "artifacts.zip"
    output.symlink_to(target)

    with pytest.raises(ValueError, match="symbolic link"):
        release_builder.build_release(output, clean=True)

    assert output.is_symlink()
    assert target.read_bytes() == b"preserve target"


def test_non_zip_destination_is_rejected_without_overwriting_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _make_source(tmp_path)
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    output = tmp_path / "README.md"
    original = b"do not replace this document"
    output.write_bytes(original)

    with pytest.raises(ValueError, match=r"must end in \.zip"):
        release_builder.build_release(output, clean=True)

    assert output.read_bytes() == original


def test_symlinked_output_parent_is_rejected_without_writing_outside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _make_source(tmp_path)
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    outside = tmp_path / "outside"
    outside.mkdir()
    output_parent = tmp_path / "redirect"
    output_parent.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="symbolic link"):
        release_builder.build_release(output_parent / "candidate.zip", clean=True)

    assert not (outside / "candidate.zip").exists()


def test_source_symlink_is_rejected_before_existing_archive_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _make_source(tmp_path)
    external = tmp_path / "external.py"
    external.write_text("SECRET = True\n", encoding="utf-8")
    (source / "external.py").symlink_to(external)
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    output = tmp_path / "candidate.zip"
    output.write_bytes(b"previous archive")

    with pytest.raises(RuntimeError, match="Symbolic links are not supported"):
        release_builder.build_release(output, clean=True)

    assert output.read_bytes() == b"previous archive"
    assert external.read_text(encoding="utf-8") == "SECRET = True\n"


def test_symlinked_integration_root_is_rejected_before_existing_archive_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _make_source(tmp_path / "actual")
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    output = tmp_path / "candidate.zip"
    release_builder.build_release(output, clean=True)
    previous_archive = output.read_bytes()
    linked_source = tmp_path / "linked-integration"
    linked_source.symlink_to(source, target_is_directory=True)
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", linked_source)

    with pytest.raises(
        RuntimeError, match="Symbolic links are not supported in release source"
    ):
        release_builder.build_release(output, clean=True)

    assert output.read_bytes() == previous_archive
    assert not list(tmp_path.glob(".candidate.zip.*.tmp"))


def test_symlinked_source_component_is_rejected_before_existing_archive_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _make_source(tmp_path / "actual")
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    output = tmp_path / "candidate.zip"
    release_builder.build_release(output, clean=True)
    previous_archive = output.read_bytes()
    alias = tmp_path / "alias"
    alias.mkdir()
    (alias / "custom_components").symlink_to(source.parent, target_is_directory=True)
    monkeypatch.setattr(
        release_builder,
        "INTEGRATION_DIR",
        alias / "custom_components" / "allpowers_ble",
    )

    with pytest.raises(
        RuntimeError, match="Symbolic links are not supported in release source"
    ):
        release_builder.build_release(output, clean=True)

    assert output.read_bytes() == previous_archive
    assert not list(tmp_path.glob(".candidate.zip.*.tmp"))


def test_zip_failure_keeps_previous_archive_and_removes_only_builder_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _make_source(tmp_path)
    monkeypatch.setattr(release_builder, "INTEGRATION_DIR", source)
    output_dir = tmp_path / "artifacts"
    output_dir.mkdir()
    output = output_dir / "candidate.zip"
    release_builder.build_release(output, clean=True)
    previous_archive = output.read_bytes()
    source_snapshot = {
        path.relative_to(source): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    }
    sentinel = output_dir / "sentinel.txt"
    sentinel.write_text("untouched", encoding="utf-8")

    class FailingZipFile:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.archive = RealZipFile(*args, **kwargs)

        def __enter__(self) -> Self:
            self.archive.__enter__()
            return self

        def __exit__(self, *args: Any) -> Any:
            return self.archive.__exit__(*args)

        def writestr(self, *args: Any, **kwargs: Any) -> None:
            raise OSError("injected archive write failure")

    monkeypatch.setattr(release_builder, "ZipFile", FailingZipFile)
    with pytest.raises(OSError, match="injected archive write failure"):
        release_builder.build_release(output, clean=True)

    assert output.read_bytes() == previous_archive
    assert sentinel.read_text(encoding="utf-8") == "untouched"
    assert not list(output_dir.glob(".candidate.zip.*.tmp"))
    assert {
        path.relative_to(source): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    } == source_snapshot
