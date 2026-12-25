#!/usr/bin/env python3
"""Build a deterministic HACS zip with integration files at archive root."""

from __future__ import annotations

import argparse
import hashlib
import os
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[3]
INTEGRATION_DIR = ROOT / "custom_components" / "allpowers_ble"
DEFAULT_OUTPUT = ROOT / "dist" / "allpowers_ble.zip"
EXCLUDED_PARTS = {"__pycache__", ".DS_Store"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
DETERMINISTIC_TIMESTAMP = (2026, 1, 1, 0, 0, 0)


NOTICE_FILES = ("LICENSE", "THIRD_PARTY_NOTICES.md")


def iter_release_files() -> list[tuple[Path, str]]:
    """Return sorted integration and authoritative notice files to ship."""
    files: list[tuple[Path, str]] = []
    for path in INTEGRATION_DIR.rglob("*"):
        if path.is_symlink():
            raise RuntimeError(
                f"Symbolic links are not supported in release input: {path}"
            )
        relative = path.relative_to(INTEGRATION_DIR)
        if not path.is_file():
            continue
        if any(part in EXCLUDED_PARTS for part in relative.parts):
            continue
        if path.suffix in EXCLUDED_SUFFIXES:
            continue
        files.append((path, path.relative_to(INTEGRATION_DIR).as_posix()))

    repository_root = INTEGRATION_DIR.parents[1]
    for name in NOTICE_FILES:
        if any(member_name == name for _, member_name in files):
            raise RuntimeError(
                f"Integration source collides with required notice: {name}"
            )
        path = repository_root / name
        if path.is_symlink():
            raise RuntimeError(
                f"Symbolic links are not supported in release input: {path}"
            )
        if not path.is_file():
            raise RuntimeError(f"Release is missing required file: {name}")
        files.append((path, name))
    return sorted(files, key=lambda item: item[1])


def _validate_output_path(output: Path) -> Path:
    """Reject output paths that could redirect into source or via a symlink."""
    candidate = output if output.is_absolute() else ROOT / output
    if ".." in candidate.parts:
        raise ValueError("Release output path must not contain parent traversal")
    candidate = Path(os.path.abspath(candidate))
    if candidate.suffix.lower() != ".zip":
        raise ValueError("Release output filename must end in .zip")

    for path in (candidate, *candidate.parents):
        if path.is_symlink():
            raise ValueError(f"Release output path contains a symbolic link: {path}")

    source = INTEGRATION_DIR.resolve()
    try:
        candidate.relative_to(source)
    except ValueError:
        pass
    else:
        raise ValueError("Release output must be outside the integration source tree")

    if candidate.exists() and not candidate.is_file():
        raise ValueError(f"Release output is not a regular file: {candidate}")
    if candidate.parent.exists() and not candidate.parent.is_dir():
        raise ValueError(
            f"Release output parent is not a directory: {candidate.parent}"
        )
    return candidate


def _validate_integration_dir() -> None:
    """Reject a redirected integration root or any symlinked path component."""
    for path in (INTEGRATION_DIR, *INTEGRATION_DIR.parents):
        if path.is_symlink():
            raise RuntimeError(
                f"Symbolic links are not supported in release source path: {path}"
            )
    if not INTEGRATION_DIR.is_dir():
        raise FileNotFoundError(f"Integration directory not found: {INTEGRATION_DIR}")


def build_release(output: Path, *, clean: bool) -> tuple[Path, str]:
    """Create the HACS archive and return its path and SHA-256 digest."""
    _validate_integration_dir()
    output = _validate_output_path(output)

    files = iter_release_files()
    required = {
        "__init__.py",
        "manifest.json",
        "translations/en.json",
        "translations/es.json",
    }
    names = {name for _, name in files}
    missing = required - names
    if missing:
        raise RuntimeError(f"Release is missing required files: {sorted(missing)}")

    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.{'clean' if clean else 'build'}.",
        suffix=".tmp",
        dir=output.parent,
    )
    os.close(descriptor)
    temporary_output = Path(temporary_name)
    try:
        with ZipFile(
            temporary_output,
            mode="w",
            compression=ZIP_DEFLATED,
            compresslevel=9,
            strict_timestamps=True,
        ) as archive:
            for source, arcname in files:
                info = ZipInfo(arcname, DETERMINISTIC_TIMESTAMP)
                info.compress_type = ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = (0o100644 & 0xFFFF) << 16
                archive.writestr(info, source.read_bytes(), compresslevel=9)

        digest = hashlib.sha256(temporary_output.read_bytes()).hexdigest()
        # --clean refreshes only the requested archive, and only after the new
        # candidate is complete. os.replace keeps an existing valid archive
        # available if validation or ZIP generation fails.
        os.replace(temporary_output, output)
    finally:
        temporary_output.unlink(missing_ok=True)

    return output, digest


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"archive path (default: {DEFAULT_OUTPUT.relative_to(ROOT)})",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="safely replace only the requested archive after a successful build",
    )
    return parser.parse_args()


def main() -> int:
    """Build the archive and print machine-readable output details."""
    args = parse_args()
    output = args.output if args.output.is_absolute() else ROOT / args.output
    archive, digest = build_release(output, clean=args.clean)
    print(f"archive={archive}")
    print(f"sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
