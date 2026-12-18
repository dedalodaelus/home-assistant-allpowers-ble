"""Publish an approved archive to its existing release and verify remote bytes."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol
from urllib.parse import quote

from scripts.repository.release.check_version import SEMVER
from scripts.repository.release.validate_release_metadata import (
    SEMVER as METADATA_SEMVER,
)
from scripts.repository.release.validate_release_metadata import checksum_bytes, sha256

ASSETS = ("allpowers_ble.zip", "allpowers_ble.zip.sha256")
RECOVERY = "docs/release-checklist.md#release-asset-recovery"
REMOTE_ERRORS = (OSError, subprocess.SubprocessError)


class RejectedCandidate(ValueError):
    """The approved candidate cannot be published to the requested release."""


class ReleaseBackend(Protocol):
    """Operations on an existing release."""

    def tag_commit(self, tag: str) -> str:
        """Resolve an exact tag to its commit."""
        ...

    def asset_names(self, tag: str) -> set[str]:
        """List the names attached to the existing release."""
        ...

    def download(self, tag: str, name: str, dest: Path) -> None:
        """Download a named asset into dest."""
        ...

    def upload(self, tag: str, path: Path) -> None:
        """Upload a missing asset without overwriting."""
        ...


class GhCliBackend:
    """Use the GitHub CLI with an explicitly scoped repository."""

    def __init__(
        self,
        repo: str,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        self.repo = repo
        self.runner = runner

    def _gh(self, *args: str, cwd: Path | None = None) -> str:
        return self.runner(
            ["gh", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
            cwd=cwd,
        ).stdout

    def tag_commit(self, tag: str) -> str:
        """Resolve the tag namespace explicitly, including annotated tags."""
        ref = quote(f"refs/tags/{tag}", safe="/")
        return self._gh(
            "api", f"repos/{self.repo}/commits/{ref}", "--jq", ".sha"
        ).strip()

    def asset_names(self, tag: str) -> set[str]:
        """List the assets attached to the existing release."""
        try:
            output = self._gh(
                "release", "view", tag, "--repo", self.repo, "--json", "assets"
            )
        except subprocess.CalledProcessError as error:
            if error.stderr.strip() == "release not found":
                raise RejectedCandidate(f"release {tag} does not exist") from error
            raise
        try:
            assets = json.loads(output)["assets"]
            if not isinstance(assets, list):
                raise TypeError("expected an asset list")
            names = [asset["name"] for asset in assets]
            if not all(isinstance(name, str) for name in names):
                raise TypeError("expected string asset names")
        except (ValueError, KeyError, TypeError) as error:
            raise OSError("invalid asset listing from gh release view") from error
        return set(names)

    def download(self, tag: str, name: str, dest: Path) -> None:
        """Download a named asset into dest."""
        self._gh(
            "release",
            "download",
            tag,
            "--repo",
            self.repo,
            "--pattern",
            name,
            "--dir",
            str(dest),
        )

    def upload(self, tag: str, path: Path) -> None:
        """Upload one named file, leaving any existing asset untouched."""
        self._gh(
            "release", "upload", tag, path.name, "--repo", self.repo, cwd=path.parent
        )


@dataclass(frozen=True)
class Result:
    """Publication outcome and operator-facing message."""

    exit_code: int
    message: str
    verified: bool = False


def _validate_candidate(
    tag: str, commit: str, digest: str, archive: Path, checksum: Path
) -> bytes:
    if not (SEMVER.fullmatch(tag) and METADATA_SEMVER.fullmatch(tag)):
        raise RejectedCandidate("expected a SemVer tag without a v prefix")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise RejectedCandidate("expected the full tag commit SHA")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise RejectedCandidate("expected the SHA-256 approved by candidate validation")
    if (archive.name, checksum.name) != ASSETS:
        raise RejectedCandidate(
            "candidate files must have the canonical release asset names"
        )
    if sha256(archive) != digest:
        raise RejectedCandidate("local ZIP differs from the approved SHA-256")
    expected_checksum = checksum_bytes(archive.name, digest)
    if checksum.read_bytes() != expected_checksum:
        raise RejectedCandidate("local checksum differs from the canonical checksum")
    return expected_checksum


def _require_tag_commit(backend: ReleaseBackend, tag: str, commit: str) -> None:
    if backend.tag_commit(tag) != commit:
        raise RejectedCandidate(
            f"tag {tag} does not resolve to approved commit {commit}"
        )


def _check_remote_assets(
    backend: ReleaseBackend, tag: str, names: list[str], digest: str, checksum: bytes
) -> None:
    with TemporaryDirectory(prefix="release-assets-") as temp_dir:
        dest = Path(temp_dir)
        for name in names:
            backend.download(tag, name, dest)
            asset = dest / name
            matches = (
                sha256(asset) == digest
                if name == ASSETS[0]
                else asset.read_bytes() == checksum
            )
            if not matches:
                raise RejectedCandidate(
                    f"{name}: conflicting existing asset; maintainer-reviewed repair required"
                )


def _incomplete(
    backend: ReleaseBackend, tag: str, error: Exception, ignored: str
) -> Result:
    try:
        remote_names = backend.asset_names(tag)
        present = ", ".join(name for name in ASSETS if name in remote_names) or "none"
    except (*REMOTE_ERRORS, RejectedCandidate):
        present = "unknown (asset listing failed)"
    return Result(
        1,
        f"{ignored}INCOMPLETE release {tag}: {error}\n"
        f"Expected assets currently present: {present}. See {RECOVERY}.",
    )


def publish(
    backend: ReleaseBackend,
    tag: str,
    commit: str,
    digest: str,
    archive: Path,
    checksum: Path,
    dry_run: bool,
) -> Result:
    """Compare, upload missing assets, and verify the resulting public pair."""
    try:
        expected_checksum = _validate_candidate(tag, commit, digest, archive, checksum)
    except (RejectedCandidate, OSError) as error:
        return Result(2, f"Rejected release candidate: {error}")

    ignored = ""
    try:
        _require_tag_commit(backend, tag, commit)
        remote_names = backend.asset_names(tag)
        extras = remote_names.difference(ASSETS)
        if extras:
            ignored = f"Ignoring other release assets: {sorted(extras)!r}\n"
        _check_remote_assets(
            backend,
            tag,
            [name for name in ASSETS if name in remote_names],
            digest,
            expected_checksum,
        )
    except RejectedCandidate as error:
        return Result(
            2, f"{ignored}Rejected release candidate: {error}. See {RECOVERY}."
        )
    except REMOTE_ERRORS as error:
        return Result(1, f"{ignored}INCOMPLETE release {tag}: {error}. See {RECOVERY}.")

    missing = [path for path in (archive, checksum) if path.name not in remote_names]
    if dry_run:
        plan = (
            f"would upload {', '.join(path.name for path in missing)}"
            if missing
            else "already complete"
        )
        return Result(0, f"{ignored}Dry run for release {tag}: {plan}")

    try:
        for path in missing:
            backend.upload(tag, path)
        if not backend.asset_names(tag).issuperset(ASSETS):
            raise RejectedCandidate(
                "one or more expected assets are missing after publication"
            )
        _check_remote_assets(backend, tag, list(ASSETS), digest, expected_checksum)
        _require_tag_commit(backend, tag, commit)
    except (*REMOTE_ERRORS, RejectedCandidate) as error:
        return _incomplete(backend, tag, error, ignored)

    return Result(
        0,
        f"{ignored}verified complete release {tag} commit={commit} sha256={digest}",
        verified=True,
    )


def main() -> int:
    """Publish or inspect release assets with gh."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--checksum", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    result = publish(
        GhCliBackend(args.repo),
        args.tag,
        args.commit,
        args.sha256,
        args.zip,
        args.checksum,
        args.dry_run,
    )
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if result.verified and summary:
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(f"{result.message}\n")
    print(result.message)
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
