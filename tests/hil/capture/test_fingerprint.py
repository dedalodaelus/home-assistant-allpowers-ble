"""Installed integration fingerprint capture contracts."""

import asyncio
import os
import shutil
import struct
import zlib
from pathlib import Path
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from custom_components.allpowers_ble.hil.trace import _integration_fingerprint, ws_build
from custom_components.allpowers_ble.hil import trace as hil_trace
from tests.hil.support.capture_fixtures import _temporary_integration


def test_packaged_brand_asset_and_notice_fingerprint_fail_and_recover(
    tmp_path: Path,
) -> None:
    package = _temporary_integration(tmp_path)
    brand = package / "brand"
    brand.mkdir()
    icon = brand / "icon.png"
    source_icon = (
        Path(__file__).resolve().parents[3]
        / "custom_components/allpowers_ble/brand/icon.png"
    )
    shutil.copyfile(source_icon, icon)
    (package / "THIRD_PARTY_NOTICES.md").write_text(
        "Third party notices fixture\n", encoding="utf-8"
    )

    expected = _integration_fingerprint(package)
    assert len(expected) == 64

    original = icon.read_bytes()
    iend = original.rfind(b"\x00\x00\x00\x00IEND")
    assert iend >= 0
    chunk_type = b"tEXt"
    payload = b"Comment\x00" + b"x" * (hil_trace.MAX_BUILD_FILE_BYTES + 1)
    chunk = (
        struct.pack(">I", len(payload))
        + chunk_type
        + payload
        + struct.pack(">I", zlib.crc32(chunk_type + payload))
    )
    icon.write_bytes(original[:iend] + chunk + original[iend:])

    with pytest.raises(OSError, match="integration file exceeds size limit"):
        _integration_fingerprint(package)

    icon.write_bytes(original)
    assert _integration_fingerprint(package) == expected


def test_default_installed_fingerprint_matches_runner_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default installed root covers the same package as the runner."""
    from custom_components import allpowers_ble
    from scripts.hil import environment

    checkout_package = tmp_path / "custom_components" / "allpowers_ble"
    shutil.copytree(Path(allpowers_ble.__file__).parent, checkout_package)
    for name in environment.RELEASE_NOTICE_FILES:
        shutil.copyfile(environment.ROOT / name, tmp_path / name)
    package = tmp_path / "installed" / "custom_components" / "allpowers_ble"
    package.parent.mkdir(parents=True)
    shutil.copytree(checkout_package, package)
    for name in environment.RELEASE_NOTICE_FILES:
        shutil.copyfile(tmp_path / name, package / name)
    monkeypatch.setattr(environment, "ROOT", tmp_path)
    monkeypatch.setattr(allpowers_ble, "__file__", str(package / "__init__.py"))

    checkout = environment.local_integration_fingerprint()
    assert checkout is not None
    assert _integration_fingerprint() == checkout

    notice = tmp_path / "LICENSE"
    notice.write_bytes(notice.read_bytes() + b"\n")
    assert environment.local_integration_fingerprint() != checkout


def test_installed_fingerprint_matches_checkout_algorithm_and_tracks_file_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.hil import environment

    checkout_package = _temporary_integration(tmp_path)
    for name in environment.RELEASE_NOTICE_FILES:
        (tmp_path / name).write_bytes(f"fixture:{name}".encode())
    package = tmp_path / "installed" / "custom_components" / "allpowers_ble"
    package.parent.mkdir(parents=True)
    shutil.copytree(checkout_package, package)
    for name in environment.RELEASE_NOTICE_FILES:
        shutil.copyfile(tmp_path / name, package / name)
    monkeypatch.setattr(environment, "ROOT", tmp_path)
    checkout = environment.local_integration_fingerprint()
    assert checkout is not None
    assert _integration_fingerprint(package) == checkout

    cache = package / "__pycache__"
    cache.mkdir()
    (cache / "module.cpython-314.pyc").write_bytes(b"generated")
    (package / "module.pyc").write_bytes(b"generated")
    assert _integration_fingerprint(package) == checkout

    source = package / "__init__.py"
    source.write_text("DOMAIN = 'changed'\n")
    assert _integration_fingerprint(package) != checkout
    source.write_text("DOMAIN = 'allpowers_ble'\n")
    extra = package / "extra.py"
    extra.write_text("EXTRA = True\n")
    assert _integration_fingerprint(package) != checkout
    extra.unlink()
    (package / "manifest.json").unlink()
    assert _integration_fingerprint(package) != checkout


def test_installed_fingerprint_rejects_symlinks_and_bounded_scan_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _temporary_integration(tmp_path)
    target = package / "__init__.py"

    monkeypatch.setattr(hil_trace, "MAX_BUILD_FILE_BYTES", 4)
    with pytest.raises(OSError, match="size limit"):
        _integration_fingerprint(package)
    monkeypatch.undo()

    package = _temporary_integration(tmp_path / "symlink")
    target = package / "__init__.py"
    outside = tmp_path / "outside.py"
    outside.write_text("PRIVATE = True")
    try:
        (package / "linked.py").symlink_to(outside)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"symlinks unavailable: {error}")
    with pytest.raises(OSError, match="symlink"):
        _integration_fingerprint(package)

    (package / "linked.py").unlink()
    real_open = os.open

    def unreadable(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if Path(path) == target:
            raise PermissionError("private path should not escape")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(hil_trace.os, "open", unreadable)
    with pytest.raises(PermissionError):
        _integration_fingerprint(package)
    monkeypatch.undo()

    package = _temporary_integration(tmp_path / "scan-error")

    def failed_scandir(_root: Path) -> Any:
        raise PermissionError("scan unavailable")

    monkeypatch.setattr(hil_trace.os, "scandir", failed_scandir)
    with pytest.raises(PermissionError, match="scan unavailable"):
        _integration_fingerprint(package)
    monkeypatch.undo()


def test_installed_fingerprint_rejects_invalid_and_oversized_trees(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root_file = tmp_path / "not-a-directory"
    root_file.write_text("file")
    with pytest.raises(OSError, match="invalid integration directory"):
        _integration_fingerprint(root_file)

    package = _temporary_integration(tmp_path / "entry-limit")
    monkeypatch.setattr(hil_trace, "MAX_BUILD_ENTRIES", 1)
    with pytest.raises(OSError, match="too many integration entries"):
        _integration_fingerprint(package)
    monkeypatch.undo()

    package = _temporary_integration(tmp_path / "file-limit")
    (package / "extra.py").write_text("EXTRA = True")
    monkeypatch.setattr(hil_trace, "MAX_BUILD_FILES", 1)
    with pytest.raises(OSError, match="too many integration files"):
        _integration_fingerprint(package)
    monkeypatch.undo()

    package = _temporary_integration(tmp_path / "total-limit")
    (package / "manifest.json").write_text("123")
    (package / "__init__.py").write_text("456")
    monkeypatch.setattr(hil_trace, "MAX_BUILD_FILE_BYTES", 4)
    monkeypatch.setattr(hil_trace, "MAX_BUILD_TOTAL_BYTES", 5)
    with pytest.raises(OSError, match="total size limit"):
        _integration_fingerprint(package)
    monkeypatch.undo()

    package = tmp_path / "empty"
    package.mkdir()
    (package / "__pycache__").mkdir()
    (package / "__pycache__" / "unused.pyc").write_bytes(b"cache")
    with pytest.raises(OSError, match="empty integration"):
        _integration_fingerprint(package)

    try:
        (tmp_path / "root-link").symlink_to(package, target_is_directory=True)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"symlinks unavailable: {error}")
    with pytest.raises(OSError, match="invalid integration directory"):
        _integration_fingerprint(tmp_path / "root-link")


def test_installed_fingerprint_rejects_escaped_and_invalid_scan_entries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _temporary_integration(tmp_path / "inside")
    outside = _temporary_integration(tmp_path / "outside")
    child = package / "nested"
    child.mkdir()
    (child / "module.py").write_text("VALUE = True")
    original_resolve = Path.resolve

    def escaped_resolve(path: Path, *, strict: bool = False) -> Path:
        if path == child:
            return outside.resolve()
        return original_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", escaped_resolve)
    with pytest.raises(OSError, match="escaped root"):
        _integration_fingerprint(package)
    monkeypatch.undo()

    def failed_scandir(_path: Path) -> Any:
        raise PermissionError("scan unavailable")

    monkeypatch.setattr(hil_trace.os, "scandir", failed_scandir)
    with pytest.raises(PermissionError, match="scan unavailable"):
        _integration_fingerprint(package)
    monkeypatch.undo()

    package = _temporary_integration(tmp_path / "special-pyc")
    (package / "fake.pyc").unlink(missing_ok=True)
    try:
        os.mkfifo(package / "fake.pyc")
        with pytest.raises(OSError, match="invalid generated integration file"):
            _integration_fingerprint(package)
        os.unlink(package / "fake.pyc")
        os.mkfifo(package / "special.dat")
        with pytest.raises(OSError, match="invalid integration file"):
            _integration_fingerprint(package)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"named pipes unavailable: {error}")


def test_installed_fingerprint_rejects_a_file_changed_during_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _temporary_integration(tmp_path)
    target = package / "__init__.py"
    real_open = os.open

    def mutate_after_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        descriptor = real_open(path, flags, *args, **kwargs)
        if Path(path) == target:
            target.write_text("DOMAIN = 'changed while reading'\n")
        return descriptor

    monkeypatch.setattr(hil_trace.os, "open", mutate_after_open)
    with pytest.raises(OSError, match="changed during scan"):
        _integration_fingerprint(package)
    monkeypatch.undo()

    package = _temporary_integration(tmp_path / "changed-after-read")
    target = package / "__init__.py"
    original_fdopen = os.fdopen

    class MutatingReader:
        def __init__(self, wrapped: Any) -> None:
            self.wrapped = wrapped

        def __enter__(self) -> Any:
            self.wrapped.__enter__()
            return self

        def __exit__(self, *args: Any) -> Any:
            return self.wrapped.__exit__(*args)

        def fileno(self) -> int:
            return self.wrapped.fileno()

        def read(self, limit: int) -> bytes:
            contents = self.wrapped.read(limit)
            target.write_text("X" * len(contents))
            return contents

    monkeypatch.setattr(
        hil_trace.os,
        "fdopen",
        lambda descriptor, mode: MutatingReader(original_fdopen(descriptor, mode)),
    )
    with pytest.raises(OSError, match="changed during scan"):
        _integration_fingerprint(package)


def test_installed_fingerprint_rejects_short_read_and_tree_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _temporary_integration(tmp_path / "short-read")
    original_fdopen = os.fdopen

    class ShortReader:
        def __init__(self, wrapped: Any) -> None:
            self.wrapped = wrapped

        def __enter__(self) -> Any:
            self.wrapped.__enter__()
            return self

        def __exit__(self, *args: Any) -> Any:
            return self.wrapped.__exit__(*args)

        def fileno(self) -> int:
            return self.wrapped.fileno()

        def read(self, _limit: int) -> bytes:
            return b"x"

    monkeypatch.setattr(
        hil_trace.os,
        "fdopen",
        lambda descriptor, mode: ShortReader(original_fdopen(descriptor, mode)),
    )
    with pytest.raises(OSError, match="changed or exceeds size limit"):
        _integration_fingerprint(package)
    monkeypatch.undo()

    package = _temporary_integration(tmp_path / "post-read-change")
    file_identity = hil_trace._file_identity
    identity_calls = 0

    def changed_after_read(metadata: os.stat_result) -> tuple[int, ...]:
        nonlocal identity_calls
        identity_calls += 1
        identity = file_identity(metadata)
        if identity_calls == 4:
            return (*identity[:-1], identity[-1] + 1)
        return identity

    monkeypatch.setattr(hil_trace, "_file_identity", changed_after_read)
    with pytest.raises(OSError, match="changed during scan"):
        _integration_fingerprint(package)
    monkeypatch.undo()

    package = _temporary_integration(tmp_path / "tree-change")
    scan = hil_trace._scan_build_tree
    calls = 0

    def change_tree(root: Path) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            (root / "added.py").write_text("ADDED = True")
        return scan(root)

    monkeypatch.setattr(hil_trace, "_scan_build_tree", change_tree)
    with pytest.raises(OSError, match="tree changed during scan"):
        _integration_fingerprint(package)


def test_ws_build_uses_executor_and_fails_closed_for_denial_and_scan_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:

    class Connection:
        def __init__(self, is_admin: bool) -> None:
            self.user = SimpleNamespace(is_admin=is_admin)
            self.results: list[tuple[Any, ...]] = []
            self.errors: list[tuple[Any, ...]] = []

        def send_result(self, request_id: int, result: Any) -> None:
            self.results.append((request_id, result))

        def send_error(self, request_id: int, code: str, message: str) -> None:
            self.errors.append((request_id, code, message))

    class Hass:
        def __init__(self) -> None:
            self.executor_calls = 0

        async def async_add_executor_job(
            self, function: Callable[..., Any], *args: Any
        ) -> Any:
            self.executor_calls += 1
            return function(*args)

    hass = Hass()
    admin = Connection(True)
    monkeypatch.setattr(hil_trace, "_integration_fingerprint", lambda: "a" * 64)
    asyncio.run(cast(Any, ws_build)(hass, admin, {"id": 7}))
    assert hass.executor_calls == 1
    assert admin.results == [(7, {"schema_version": 1, "fingerprint": "a" * 64})]

    denied = Connection(False)
    asyncio.run(cast(Any, ws_build)(hass, denied, {"id": 8}))
    assert denied.errors[0][1] == "unauthorized"
    assert hass.executor_calls == 1

    def fail_scan() -> Any:
        raise OSError("sensitive filesystem path")

    monkeypatch.setattr(hil_trace, "_integration_fingerprint", fail_scan)
    failed = Connection(True)
    asyncio.run(cast(Any, ws_build)(hass, failed, {"id": 9}))
    assert failed.errors == [(9, "scan_failed", "Integration fingerprint unavailable")]
    assert "sensitive" not in repr(failed.errors)
