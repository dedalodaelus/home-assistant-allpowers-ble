#!/usr/bin/env python3
"""Exercise the generated release ZIP as an installed real-HA integration."""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[3]
SMOKE_CASE = ROOT / "tests" / "release_archive_smoke_case.py"
REQUIRED_FILES = {
    "__init__.py",
    "manifest.json",
    "translations/en.json",
    "translations/es.json",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "device_client/core.py",
    "device_client/decisions/__init__.py",
    "protocol/__init__.py",
    "hil/__init__.py",
}
REQUIRED_LAYOUT = {
    "__init__.py",
    "manifest.json",
    "translations/en.json",
    "translations/es.json",
}
NOTICE_FILES = ("LICENSE", "THIRD_PARTY_NOTICES.md")
MISSING_MODULE = "device_client/core.py"
MISSING_MODULE_IMPORT = "custom_components.allpowers_ble.device_client.core"


def parse_args() -> argparse.Namespace:
    """Parse the candidate artifact paths."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--checksum", type=Path, required=True)
    return parser.parse_args()


def validate_archive(
    archive_path: Path,
    checksum_path: Path,
    *,
    allow_missing_module: bool = False,
) -> list[str]:
    """Check the existing checksum, ZIP integrity, required paths, and safety."""
    checksum_parts = checksum_path.read_text(encoding="utf-8").split()
    if len(checksum_parts) != 2 or checksum_parts[1] != archive_path.name:
        raise ValueError("release checksum sidecar has an invalid filename or format")
    expected_digest = checksum_parts[0]
    actual_digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    if expected_digest != actual_digest:
        raise ValueError("release ZIP does not match its checksum sidecar")

    with ZipFile(archive_path) as source:
        bad_member = source.testzip()
        if bad_member is not None:
            raise ValueError(f"release ZIP has a corrupt member: {bad_member}")
        names = source.namelist()
        _validate_member_names(names)
        required_files = REQUIRED_FILES - (
            {MISSING_MODULE} if allow_missing_module else set()
        )
        missing = required_files - set(names)
        if missing:
            raise ValueError(
                f"release ZIP missing required smoke files: {sorted(missing)}"
            )
        if not REQUIRED_LAYOUT.issubset(names):
            raise ValueError("release ZIP does not have the expected root layout")
        for notice in NOTICE_FILES:
            if source.read(notice) != (ROOT / notice).read_bytes():
                raise ValueError(
                    f"release ZIP notice differs from repository: {notice}"
                )
    return names


def _validate_member_names(names: list[str]) -> None:
    """Reject traversal, duplicate, absolute, and non-regular archive entries."""
    if len(names) != len(set(names)):
        raise ValueError("release ZIP contains duplicate member names")
    for name in names:
        path = PurePosixPath(name)
        if (
            not name
            or "\\" in name
            or path.is_absolute()
            or not path.parts
            or any(part in {"", ".", ".."} for part in path.parts)
            or (path.parts and ":" in path.parts[0])
            or name.startswith("custom_components/")
        ):
            raise ValueError(f"unsafe release ZIP member path: {name!r}")


def extract_archive(archive_path: Path, destination: Path) -> None:
    """Extract regular files only and ensure every output stays under destination."""
    package_dir = destination / "custom_components" / "allpowers_ble"
    package_dir.mkdir(parents=True)
    with ZipFile(archive_path) as source:
        for member in source.infolist():
            relative = PurePosixPath(member.filename)
            target = package_dir.joinpath(*relative.parts)
            if not target.resolve().is_relative_to(package_dir.resolve()):
                raise ValueError(
                    f"release ZIP member escapes extraction root: {member.filename}"
                )
            mode = member.external_attr >> 16
            if stat.S_ISLNK(mode) or (
                mode and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))
            ):
                raise ValueError(
                    f"release ZIP contains a non-regular member: {member.filename}"
                )
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open(member) as input_file, target.open("xb") as output_file:
                shutil.copyfileobj(input_file, output_file)


def write_checksum(archive_path: Path, checksum_path: Path) -> None:
    """Create the standard sidecar for a disposable regression ZIP."""
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    checksum_path.write_text(f"{digest}  {archive_path.name}\n", encoding="utf-8")


def make_missing_module_archive(source: Path, destination: Path) -> None:
    """Create a disposable valid-layout ZIP with one required module omitted."""
    with (
        ZipFile(source) as source_zip,
        ZipFile(destination, "w", compression=ZIP_DEFLATED) as target_zip,
    ):
        for info in source_zip.infolist():
            if info.filename != MISSING_MODULE:
                target_zip.writestr(info, source_zip.read(info.filename))


def _pytest_config(config_dir: Path) -> str:
    """Return minimal plugin configuration with no checkout conftest loading."""
    return "\n".join(
        (
            "[pytest]",
            "addopts = -ra --strict-config --strict-markers",
            "asyncio_mode = auto",
            f"ha_test_root = {ROOT / 'tests'}",
            f"ha_test_config_dir = {config_dir}",
            "",
        )
    )


def run_smoke(
    archive_path: Path,
    *,
    temp_root: Path,
    checksum_path: Path | None = None,
    source_fallback: bool = False,
    allow_missing_module: bool = False,
) -> tuple[int, str, float]:
    """Run the standalone HA test in a fresh pytest process."""
    run_root = temp_root / f"run-{len(tuple(temp_root.iterdir()))}"
    config_dir = run_root / "config"
    config_dir.mkdir(parents=True)
    validate_archive(
        archive_path,
        checksum_path or _sidecar_path(archive_path),
        allow_missing_module=allow_missing_module,
    )
    extract_archive(archive_path, config_dir)
    test_file = run_root / "test_installed_archive.py"
    shutil.copyfile(SMOKE_CASE, test_file)
    config_file = run_root / "pytest.ini"
    config_file.write_text(_pytest_config(config_dir), encoding="utf-8")
    basetemp = run_root / "pytest-tmp"
    cache_dir = run_root / "pytest-cache"
    env = os.environ.copy()
    env["USE_REAL_HOMEASSISTANT"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env.pop("PYTHONPATH", None)
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_PLUGINS", None)
    env.pop("ALLPOWERS_RELEASE_SOURCE_PATH", None)
    if source_fallback:
        env["ALLPOWERS_RELEASE_SOURCE_PATH"] = str(ROOT)
    command = [
        sys.executable,
        "-B",
        "-I",
        "-m",
        "pytest",
        "-p",
        "pytest_homeassistant.bootstrap",
        "-p",
        "pytest_asyncio.plugin",
        "-p",
        "pytest_socket",
        "-c",
        str(config_file),
        str(test_file),
        f"--basetemp={basetemp}",
        "-o",
        f"cache_dir={cache_dir}",
    ]
    started = perf_counter()
    result = subprocess.run(
        command,
        cwd=run_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    elapsed = perf_counter() - started
    output = result.stdout + result.stderr
    shutil.rmtree(basetemp, ignore_errors=True)
    shutil.rmtree(cache_dir, ignore_errors=True)
    return result.returncode, output, elapsed


def _sidecar_path(archive_path: Path) -> Path:
    """Return a neighboring standard .sha256 sidecar path."""
    return archive_path.with_name(f"{archive_path.name}.sha256")


def _report_expected_failure(
    label: str,
    result: tuple[int, str, float],
    expected_marker: str,
) -> float:
    code, output, elapsed = result
    failure_summary = "1 failed" in output
    if code != 1 or not failure_summary or expected_marker not in output:
        raise RuntimeError(
            f"{label} regression did not produce the expected single test failure; "
            f"exit={code}\n{output}"
        )
    matched_cause = next(
        line.strip() for line in output.splitlines() if expected_marker in line
    )
    print(f"{label}: expected failure confirmed ({elapsed:.2f}s): {matched_cause}")
    return elapsed


def main() -> int:
    """Validate the intact candidate and both negative regressions."""
    args = parse_args()
    archive_path = args.archive.resolve()
    checksum_path = args.checksum.resolve()
    validate_archive(archive_path, checksum_path)
    started = perf_counter()
    with TemporaryDirectory(prefix="allpowers-release-smoke-") as temporary:
        temp_root = Path(temporary)
        intact = run_smoke(
            archive_path, temp_root=temp_root, checksum_path=checksum_path
        )
        if intact[0] != 0:
            raise RuntimeError(f"intact release ZIP smoke failed:\n{intact[1]}")
        print(f"intact candidate: passed ({intact[2]:.2f}s)")

        broken_archive = temp_root / "allpowers_ble-missing-module.zip"
        make_missing_module_archive(archive_path, broken_archive)
        broken_checksum = _sidecar_path(broken_archive)
        write_checksum(broken_archive, broken_checksum)
        validate_archive(broken_archive, broken_checksum, allow_missing_module=True)

        missing = run_smoke(
            broken_archive, temp_root=temp_root, allow_missing_module=True
        )
        missing_elapsed = _report_expected_failure(
            "missing-module archive", missing, MISSING_MODULE_IMPORT
        )
        fallback = run_smoke(
            broken_archive,
            temp_root=temp_root,
            source_fallback=True,
            allow_missing_module=True,
        )
        fallback_elapsed = _report_expected_failure(
            "source-tree fallback guard",
            fallback,
            "module loaded outside extracted integration archive",
        )

        restored = run_smoke(
            archive_path, temp_root=temp_root, checksum_path=checksum_path
        )
        if restored[0] != 0:
            raise RuntimeError(
                f"restored intact release ZIP smoke failed:\n{restored[1]}"
            )
        print(f"restored intact candidate: passed ({restored[2]:.2f}s)")

    total = perf_counter() - started
    print(
        "release_archive_smoke_seconds="
        f"{total:.2f} (positive={intact[2] + restored[2]:.2f}, "
        f"negative={missing_elapsed + fallback_elapsed:.2f})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
