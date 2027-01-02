"""Exercise publication and recovery using bytes from the real release builder."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from scripts.repository.release import publish_release_assets as publisher
from scripts.repository.release.build_release import build_release
from scripts.repository.release.validate_release_metadata import write_checksum
from tests.repository.version_cases import INVALID_SEMVER, VALID_SEMVER

TAG = "1.2.3"
COMMIT = "a" * 40
ZIP, CHECKSUM = publisher.ASSETS


@dataclass(frozen=True)
class Candidate:
    archive: Path
    checksum: Path
    digest: str

    @property
    def assets(self) -> dict[str, bytes]:
        return {ZIP: self.archive.read_bytes(), CHECKSUM: self.checksum.read_bytes()}


@pytest.fixture
def candidate(tmp_path: Path) -> Candidate:
    archive, digest = build_release(tmp_path / ZIP, clean=True)
    checksum = tmp_path / CHECKSUM
    write_checksum(checksum, archive.name, digest)
    return Candidate(archive, checksum, digest)


class FakeReleaseBackend:
    """Store release bytes and simulate failed or corrupted transfers."""

    def __init__(
        self, assets: dict[str, bytes] | None = None, *, expected_tag: str = TAG
    ) -> None:
        self.assets = assets if assets is not None else {}
        self.expected_tag = expected_tag
        self.calls: list[str] = []
        self.uploads: list[str] = []
        self.fail_upload = ""
        self.corrupt_upload = ""
        self.retag_on_upload = False
        self.commit = COMMIT
        self.release_exists = True

    def tag_commit(self, tag: str) -> str:
        assert tag == self.expected_tag
        self.calls.append("tag_commit")
        return self.commit

    def asset_names(self, tag: str) -> set[str]:
        assert tag == self.expected_tag
        self.calls.append("asset_names")
        if not self.release_exists:
            raise publisher.RejectedCandidate(f"release {tag} does not exist")
        return set(self.assets)

    def download(self, tag: str, name: str, dest: Path) -> None:
        assert tag == self.expected_tag
        self.calls.append(f"download {name}")
        (dest / name).write_bytes(self.assets[name])

    def upload(self, tag: str, path: Path) -> None:
        assert tag == self.expected_tag
        self.calls.append(f"upload {path.name}")
        self.uploads.append(path.name)
        assert path.name not in self.assets
        if path.name == self.fail_upload:
            raise OSError(f"failed upload of {path.name}")
        self.assets[path.name] = (
            b"corrupted" if path.name == self.corrupt_upload else path.read_bytes()
        )
        if self.retag_on_upload:
            self.commit = "b" * 40


def _publish(
    backend: publisher.ReleaseBackend,
    candidate: Candidate,
    *,
    tag: str = TAG,
    dry_run: bool = False,
) -> publisher.Result:
    return publisher.publish(
        backend,
        tag,
        COMMIT,
        candidate.digest,
        candidate.archive,
        candidate.checksum,
        dry_run,
    )


@pytest.mark.parametrize(
    ("existing", "uploads"),
    [
        ((), [ZIP, CHECKSUM]),
        ((ZIP,), [CHECKSUM]),
        ((CHECKSUM,), [ZIP]),
        ((ZIP, CHECKSUM), []),
    ],
)
def test_publishes_only_missing_assets_and_verifies_remote_pair(
    candidate: Candidate, existing: tuple[str, ...], uploads: list[str]
) -> None:
    expected = candidate.assets
    backend = FakeReleaseBackend({name: expected[name] for name in existing})
    backend.assets["notes.txt"] = b"retain these notes"

    result = _publish(backend, candidate)

    assert backend.assets == {**expected, "notes.txt": b"retain these notes"}
    assert backend.uploads == uploads
    assert backend.calls[-4:] == [
        "asset_names",
        f"download {ZIP}",
        f"download {CHECKSUM}",
        "tag_commit",
    ]
    assert result.exit_code == 0
    assert result.verified
    assert "notes.txt" in result.message
    assert (
        f"verified complete release {TAG} commit={COMMIT} sha256={candidate.digest}"
        in result.message
    )

    backend.uploads.clear()
    rerun = _publish(backend, candidate)
    assert rerun.verified
    assert not backend.uploads
    assert backend.assets == {**expected, "notes.txt": b"retain these notes"}


@pytest.mark.parametrize(("failed", "remaining"), [(ZIP, ()), (CHECKSUM, (ZIP,))])
def test_recovers_from_an_interrupted_upload(
    candidate: Candidate, failed: str, remaining: tuple[str, ...]
) -> None:
    backend = FakeReleaseBackend()
    backend.fail_upload = failed

    result = _publish(backend, candidate)

    assert backend.assets == {name: candidate.assets[name] for name in remaining}
    assert result.exit_code == 1
    assert "INCOMPLETE" in result.message
    assert (
        f"Expected assets currently present: {', '.join(remaining) or 'none'}"
        in result.message
    )
    assert "verified complete" not in result.message

    backend.fail_upload = ""
    backend.uploads.clear()
    recovered = _publish(backend, candidate)
    assert backend.uploads == [
        name for name in (ZIP, CHECKSUM) if name not in remaining
    ]
    assert backend.assets == candidate.assets
    assert recovered.verified


@pytest.mark.parametrize("name", [ZIP, CHECKSUM])
@pytest.mark.parametrize("dry_run", [False, True])
def test_conflict_rejects_without_uploading(
    candidate: Candidate, name: str, dry_run: bool
) -> None:
    backend = FakeReleaseBackend({name: b"conflicting"})

    result = _publish(backend, candidate, dry_run=dry_run)

    assert result.exit_code == 2
    assert (
        "conflicting existing asset; maintainer-reviewed repair required"
        in result.message
    )
    assert not backend.uploads
    assert backend.assets == {name: b"conflicting"}


@pytest.mark.parametrize("existing", [(), (ZIP,), (CHECKSUM,), (ZIP, CHECKSUM)])
def test_dry_run_reports_plan_without_uploading(
    candidate: Candidate, existing: tuple[str, ...]
) -> None:
    initial = {name: candidate.assets[name] for name in existing}
    backend = FakeReleaseBackend(initial.copy())

    result = _publish(backend, candidate, dry_run=True)

    assert result.exit_code == 0
    assert not result.verified
    missing = [name for name in (ZIP, CHECKSUM) if name not in existing]
    assert (
        "would upload " + ", ".join(missing) if missing else "already complete"
    ) in result.message
    assert "verified complete" not in result.message
    assert not backend.uploads
    assert backend.assets == initial


@pytest.mark.parametrize("tag", ["v1.2.3", "bogus", "1.2.3- release"])
def test_rejects_unauthorized_tag_before_remote_call(
    candidate: Candidate, tag: str
) -> None:
    backend = FakeReleaseBackend()

    result = _publish(backend, candidate, tag=tag)

    assert result.exit_code == 2
    assert not backend.calls
    assert not backend.assets


@pytest.mark.parametrize("tag", VALID_SEMVER)
def test_dry_run_accepts_semver_release_tags(candidate: Candidate, tag: str) -> None:
    backend = FakeReleaseBackend(expected_tag=tag)

    result = _publish(backend, candidate, tag=tag, dry_run=True)

    assert result.exit_code == 0
    assert not backend.uploads


@pytest.mark.parametrize("tag", INVALID_SEMVER)
def test_rejects_non_semver_release_tags_before_remote_call(
    candidate: Candidate, tag: str
) -> None:
    backend = FakeReleaseBackend(expected_tag=tag)

    result = _publish(backend, candidate, tag=tag, dry_run=True)

    assert result.exit_code == 2
    assert "expected a SemVer tag without a v prefix" in result.message
    assert not backend.calls
    assert not backend.assets


@pytest.mark.parametrize("release_exists", [False, True])
def test_rejects_missing_release_or_wrong_commit(
    candidate: Candidate, release_exists: bool
) -> None:
    backend = FakeReleaseBackend()
    backend.release_exists = release_exists
    if release_exists:
        backend.commit = "b" * 40

    result = _publish(backend, candidate)

    assert result.exit_code == 2
    assert ("approved commit" if release_exists else "does not exist") in result.message
    assert not backend.uploads
    assert not backend.assets


@pytest.mark.parametrize(
    "bad_checksum", [None, b"malformed\n", b"0" * 64 + b"  allpowers_ble.zip\n"]
)
def test_rejects_wrong_local_digest_or_checksum_before_remote_call(
    candidate: Candidate, bad_checksum: bytes | None
) -> None:
    backend = FakeReleaseBackend()
    if bad_checksum is None:
        candidate.archive.write_bytes(b"different ZIP bytes")
    else:
        candidate.checksum.write_bytes(bad_checksum)

    result = _publish(backend, candidate)

    assert result.exit_code == 2
    assert (
        "local ZIP differs" if bad_checksum is None else "local checksum differs"
    ) in result.message
    assert not backend.calls
    assert not backend.assets


@pytest.mark.parametrize("bad_asset", [ZIP, CHECKSUM])
def test_reports_failure_if_remote_verification_finds_corruption(
    candidate: Candidate, bad_asset: str
) -> None:
    backend = FakeReleaseBackend()
    backend.corrupt_upload = bad_asset

    result = _publish(backend, candidate)

    assert result.exit_code == 1
    assert "INCOMPLETE" in result.message
    assert "verified complete" not in result.message
    assert backend.assets == {**candidate.assets, bad_asset: b"corrupted"}


def test_rejects_completion_if_tag_moves_during_upload(candidate: Candidate) -> None:
    backend = FakeReleaseBackend()
    backend.retag_on_upload = True

    result = _publish(backend, candidate)

    assert backend.assets == candidate.assets
    assert result.exit_code == 1
    assert "approved commit" in result.message
    assert "verified complete" not in result.message


def test_checksum_format_matches_metadata_writer(candidate: Candidate) -> None:
    assert (
        publisher.checksum_bytes(ZIP, candidate.digest)
        == candidate.checksum.read_bytes()
    )
    assert candidate.checksum.read_bytes() == f"{candidate.digest}  {ZIP}\n".encode()


@pytest.mark.parametrize(
    ("output", "stderr", "exit_code", "message"),
    [
        ("invalid JSON", "", 1, "invalid asset listing"),
        ("{}", "", 1, "invalid asset listing"),
        ('{"assets": {}}', "", 1, "invalid asset listing"),
        ('{"assets": [{"name": 42}]}', "", 1, "invalid asset listing"),
        ("", "release not found\n", 2, f"release {TAG} does not exist"),
        ("", "HTTP 503", 1, "INCOMPLETE release"),
    ],
)
def test_gh_cli_listing_failure_prevents_upload(
    candidate: Candidate, output: str, stderr: str, exit_code: int, message: str
) -> None:
    def run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[1] == "api":
            return subprocess.CompletedProcess(args, 0, stdout=COMMIT)
        assert args[1:3] == ["release", "view"]
        if stderr:
            raise subprocess.CalledProcessError(1, args, stderr=stderr)
        return subprocess.CompletedProcess(args, 0, stdout=output)

    result = _publish(publisher.GhCliBackend("owner/repo", run), candidate)

    assert result.exit_code == exit_code
    assert not result.verified
    assert message in result.message
    assert publisher.RECOVERY in result.message


def test_gh_cli_scopes_requests_and_uses_non_clobbering_commands(
    candidate: Candidate,
) -> None:
    calls: list[list[str]] = []
    repo = "owner/repo"

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        assert kwargs["check"]
        assert not kwargs.get("shell", False)
        match args[1:3]:
            case ["api", _]:
                output = COMMIT
            case ["release", "view"]:
                output = '{"assets": [{"name": "allpowers_ble.zip"}]}'
            case _:
                output = ""
        return subprocess.CompletedProcess(args, 0, stdout=output)

    backend = publisher.GhCliBackend(repo, run)
    assert backend.tag_commit(TAG) == COMMIT
    assert backend.asset_names(TAG) == {ZIP}
    backend.download(TAG, ZIP, candidate.archive.parent)
    backend.upload(TAG, candidate.archive)

    assert calls[0] == [
        "gh",
        "api",
        f"repos/{repo}/commits/refs/tags/{TAG}",
        "--jq",
        ".sha",
    ]
    assert all(call[3:6] == [TAG, "--repo", repo] for call in calls[1:3])
    assert calls[3] == ["gh", "release", "upload", TAG, ZIP, "--repo", repo]
    assert all("--clobber" not in call for call in calls)
