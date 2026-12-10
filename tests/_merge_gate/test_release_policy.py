"""Behavioral tests for the Python policy module used by Merge gate."""

from __future__ import annotations

import json
from typing import Any

import pytest
from scripts.repository.automation import merge_gate, promotion_metadata
from scripts.repository.automation.merge_gate import (
    REQUIRED_CHECKS,
    REQUIRED_EVIDENCE_IDS,
    REQUIRED_WORKFLOWS,
    GateError,
    run_gate,
)

BASE_SHA = "base-current"
HEAD_SHA = "head-current"
TESTED_SHA = "merge-current"
PR_NUMBER = 396
OWNER = "owner"
REPO = "repo"


def _heading(version: str) -> str:
    return f"## [{version}](https://example.test/compare/previous...{version})"


class FakeApi:
    def __init__(
        self,
        *,
        base_ref: str = "devel",
        head_ref: str = "main",
        base_sha: str = BASE_SHA,
        head_sha: str = HEAD_SHA,
        base_version: str = "1.0.0",
        head_version: str = "1.2.0",
        base_repo: str | None = f"{OWNER}/{REPO}",
        head_repo: str | None = f"{OWNER}/{REPO}",
        files: list[dict[str, Any]] | None = None,
    ) -> None:
        self.base_ref = base_ref
        self.head_ref = head_ref
        self.base_sha = base_sha
        self.head_sha = head_sha
        self.base_version = base_version
        self.head_version = head_version
        self.base_repo = base_repo
        self.head_repo = head_repo
        self.files = files or []
        self.runs = self._success_runs()
        self.contents = self._metadata_contents()
        self.current_pr_overrides: dict[str, Any] = {}
        self.run_pages: list[list[dict[str, Any]]] | None = None

    def _metadata_contents(self) -> dict[tuple[str, str], str]:
        base_changelog = f"# Changelog\n\n{_heading(self.base_version)}\n"
        head_changelog = (
            f"# Changelog\n\n{_heading(self.head_version)}\n"
            f"\n{_heading(self.base_version)}\n"
        )
        return {
            (
                self.base_sha,
                "custom_components/allpowers_ble/manifest.json",
            ): json.dumps({"version": self.base_version}),
            (
                self.head_sha,
                "custom_components/allpowers_ble/manifest.json",
            ): json.dumps({"version": self.head_version}),
            (self.base_sha, ".release-please-manifest.json"): json.dumps(
                {".": self.base_version}
            ),
            (self.head_sha, ".release-please-manifest.json"): json.dumps(
                {".": self.head_version}
            ),
            (self.base_sha, "CHANGELOG.md"): base_changelog,
            (self.head_sha, "CHANGELOG.md"): head_changelog,
        }

    def _success_runs(self) -> list[dict[str, Any]]:
        values = []
        self.workflow_runs = {}
        self.workflows = {}
        self.workflow_jobs = {}
        for index, name in enumerate(REQUIRED_CHECKS, start=10):
            workflow_id = index + 1000
            association = {
                "number": PR_NUMBER,
                "base": {"sha": self.base_sha},
                "head": {"sha": self.head_sha},
            }
            self.workflow_runs[workflow_id] = {
                "event": "pull_request",
                "id": workflow_id,
                "workflow_id": workflow_id,
                "run_number": index,
                "run_attempt": 1,
                "status": "completed",
                "head_sha": self.head_sha,
                "display_title": (
                    f"evidence w={REQUIRED_EVIDENCE_IDS[name][0]} "
                    f"j={REQUIRED_EVIDENCE_IDS[name][1]} pr={PR_NUMBER} "
                    f"r={OWNER}/{REPO} b={self.base_sha} h={self.head_sha} "
                    f"s={TESTED_SHA}"
                ),
            }
            workflow_name = REQUIRED_WORKFLOWS[name]
            self.workflows[workflow_id] = {
                "name": workflow_name,
                "path": merge_gate.WORKFLOW_PATHS[workflow_name],
            }
            values.append(
                {
                    "id": index,
                    "name": name,
                    "head_sha": self.head_sha,
                    "status": "completed",
                    "conclusion": "success",
                    "pull_requests": [association],
                    "details_url": (
                        f"https://github.com/{OWNER}/{REPO}/actions/runs/"
                        f"{workflow_id}/job/1"
                    ),
                }
            )
            self.workflow_jobs[(workflow_id, 1)] = [
                {
                    "id": workflow_id + 10000,
                    "run_id": workflow_id,
                    "run_attempt": 1,
                    "name": name,
                    "status": "completed",
                    "conclusion": "success",
                    "check_run_url": (
                        f"https://api.github.com/repos/{OWNER}/{REPO}/check-runs/{index}"
                    ),
                }
            ]
        return values

    def pull_request(self, number: int) -> dict[str, Any]:
        assert number == PR_NUMBER
        value = {
            "number": number,
            "merge_commit_sha": TESTED_SHA,
            "title": "chore(ci): synchronize main into devel",
            "draft": False,
            "user": {"login": "maintainer", "type": "User"},
            "base": {
                "ref": self.base_ref,
                "sha": self.base_sha,
                "repo": {"full_name": self.base_repo},
            },
            "head": {
                "ref": self.head_ref,
                "sha": self.head_sha,
                "repo": {"full_name": self.head_repo},
            },
        }
        value.update(self.current_pr_overrides)
        return value

    def pull_request_files(self, number: int) -> list[dict[str, Any]]:
        assert number == PR_NUMBER
        return self.files

    def compare(self, base: str, head: str) -> dict[str, Any]:
        assert (base, head) == ("main", self.head_sha)
        return {"status": "ahead"}

    def content(
        self, path: str, ref: str, repository_full_name: str | None = None
    ) -> str:
        try:
            return self.contents[(ref, path)]
        except KeyError as error:
            raise GateError(f"GitHub returned no file at {ref}:{path}") from error

    def check_runs(self, ref: str) -> list[dict[str, Any]]:
        assert ref == self.head_sha
        if self.run_pages is not None:
            return (
                self.run_pages.pop(0) if len(self.run_pages) > 1 else self.run_pages[0]
            )
        return self.runs

    def workflow_run(self, run_id: int) -> dict[str, Any]:
        return self.workflow_runs[run_id]

    def workflow(self, workflow_id: int) -> dict[str, Any]:
        return self.workflows[workflow_id]

    def workflow_run_attempt_jobs(
        self, run_id: int, attempt: int
    ) -> list[dict[str, Any]]:
        return self.workflow_jobs.get((run_id, attempt), [])


def _event(api: FakeApi, *, action: str = "opened") -> dict[str, Any]:
    return {
        "action": action,
        "pull_request": api.pull_request(PR_NUMBER),
        "changes": {"title": {"from": "old", "to": "new"}}
        if action == "edited"
        else {},
    }


def _run(api: FakeApi, *, action: str = "opened") -> list[str]:
    messages: list[str] = []
    run_gate(_event(api, action=action), api, OWNER, REPO, log=messages.append)
    return messages


def _add_ci_attempt(
    api: FakeApi,
    *,
    attempt: int,
    status: str,
    conclusion: str | None,
    add_check_run: bool = True,
) -> dict[str, Any]:
    run_id = 1010
    check_id = 510 + attempt
    workflow_run = api.workflow_runs[run_id]
    workflow_run["run_attempt"] = attempt
    workflow_run["status"] = "completed" if status == "completed" else "in_progress"
    candidate = {
        **next(run for run in api.runs if run["name"] == REQUIRED_CHECKS[0]),
        "id": check_id,
        "status": status,
        "conclusion": conclusion,
        "details_url": f"https://github.com/{OWNER}/{REPO}/actions/runs/{run_id}/job/{attempt}",
    }
    if add_check_run:
        api.runs.append(candidate)
    api.workflow_jobs[(run_id, attempt)] = [
        {
            "id": 20000 + attempt,
            "run_id": run_id,
            "run_attempt": attempt,
            "name": REQUIRED_CHECKS[0],
            "status": status,
            "conclusion": conclusion,
            "check_run_url": (
                f"https://api.github.com/repos/{OWNER}/{REPO}/check-runs/{check_id}"
            ),
        }
    ]
    return candidate


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def now(self) -> float:
        return self.value

    def sleep(self, seconds: float) -> None:
        self.value += seconds

    def sleep_to_missing_grace(self, _seconds: float) -> None:
        self.value = 601.0

    def sleep_to_timeout(self, _seconds: float) -> None:
        self.value = 1801.0


def test_same_repository_sync_accepts_new_release_metadata_and_checks() -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])

    messages = _run(api)

    assert messages[-1] == "All required checks completed successfully."


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda api: api.contents.__setitem__(
                (HEAD_SHA, "custom_components/allpowers_ble/manifest.json"),
                json.dumps({"version": "0.9.0"}),
            ),
            "Integration version regressed",
        ),
        (
            lambda api: api.contents.__setitem__(
                (HEAD_SHA, ".release-please-manifest.json"), json.dumps({})
            ),
            "removed package history",
        ),
        (
            lambda api: api.contents.__setitem__(
                (HEAD_SHA, ".release-please-manifest.json"),
                json.dumps({".": "not-a-version"}),
            ),
            "Invalid semantic version",
        ),
    ],
)
def test_sync_rejects_release_metadata_regressions_and_malformed_versions(
    mutate: Any, message: str
) -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    mutate(api)

    with pytest.raises(GateError, match=message):
        _run(api)


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (
            "custom_components/allpowers_ble/manifest.json",
            "{}",
            "string versions",
        ),
        (
            "custom_components/allpowers_ble/manifest.json",
            json.dumps({"version": 12}),
            "string versions",
        ),
        (
            "custom_components/allpowers_ble/manifest.json",
            "[]",
            "JSON objects",
        ),
        (".release-please-manifest.json", "[]", "version objects"),
        (
            ".release-please-manifest.json",
            json.dumps({".": None}),
            "versions must be strings",
        ),
    ],
)
def test_sync_rejects_missing_non_string_or_malformed_metadata(
    path: str, value: str, message: str
) -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    api.contents[(HEAD_SHA, path)] = value

    with pytest.raises(GateError, match=message):
        _run(api)


def test_sync_rejects_missing_manifest_content() -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    api.contents.pop((HEAD_SHA, "custom_components/allpowers_ble/manifest.json"))

    with pytest.raises(GateError, match="no file at head-current"):
        _run(api)


def test_release_precedence_handles_prerelease_and_rejects_leading_zero() -> None:
    assert promotion_metadata.semver_key("1.2.3-rc.2") < promotion_metadata.semver_key(
        "1.2.3-rc.10"
    )
    assert promotion_metadata.semver_key("1.2.3-rc.10") < promotion_metadata.semver_key(
        "1.2.3"
    )
    api = FakeApi(
        base_version="1.2.3-rc.2",
        head_version="1.2.3",
        files=[{"filename": "CHANGELOG.md"}],
    )
    assert _run(api)[-1] == "All required checks completed successfully."

    invalid = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    invalid.contents[(HEAD_SHA, ".release-please-manifest.json")] = json.dumps(
        {".": "1.2.3-01"}
    )
    with pytest.raises(GateError, match="Invalid semantic version"):
        _run(invalid)


def test_sync_rejects_removed_historical_changelog_heading() -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    api.contents[(BASE_SHA, "CHANGELOG.md")] = (
        "# Changelog\n\n" + _heading("1.0.0") + "\n\n" + _heading("0.9.0")
    )
    api.contents[(HEAD_SHA, "CHANGELOG.md")] = (
        "# Changelog\n\n" + _heading("1.2.0") + "\n\n" + _heading("1.0.0")
    )

    with pytest.raises(GateError, match="Changelog history was removed for 0.9.0"):
        _run(api)


def test_promotion_rejects_release_metadata_file_changes() -> None:
    api = FakeApi(
        base_ref="main",
        head_ref="devel",
        base_version="1.2.0",
        head_version="1.2.0",
        files=[{"filename": ".release-please-manifest.json"}],
    )

    with pytest.raises(
        GateError,
        match="is managed",
    ):
        _run(api)


def test_promotion_rejects_integration_version_changes() -> None:
    api = FakeApi(
        base_ref="main",
        head_ref="devel",
        base_version="1.2.0",
        head_version="1.3.0",
        files=[{"filename": "README.md"}],
    )

    with pytest.raises(
        GateError, match="Promotion must preserve the integration version"
    ):
        _run(api)


def test_promotion_with_unchanged_release_metadata_is_allowed() -> None:
    api = FakeApi(
        base_ref="main",
        head_ref="devel",
        base_version="1.2.0",
        head_version="1.2.0",
        files=[{"filename": "README.md"}],
    )
    api.contents[(HEAD_SHA, "CHANGELOG.md")] = api.contents[(BASE_SHA, "CHANGELOG.md")]

    assert _run(api)[-1] == "All required checks completed successfully."


def test_ordinary_feature_cannot_update_release_manifest_version() -> None:
    api = FakeApi(
        head_ref="feature/release-bump",
        head_version="1.1.0",
        files=[{"filename": "custom_components/allpowers_ble/manifest.json"}],
    )

    with pytest.raises(GateError, match="must preserve the integration version"):
        _run(api)


@pytest.mark.parametrize(
    "file_change",
    [
        {
            "filename": "custom_components/allpowers_ble/manifest.json",
            "status": "removed",
        },
        {
            "filename": "docs/manifest.json",
            "previous_filename": "custom_components/allpowers_ble/manifest.json",
            "status": "renamed",
        },
    ],
)
def test_feature_pr_cannot_delete_or_rename_integration_manifest(
    file_change: dict[str, Any],
) -> None:
    api = FakeApi(head_ref="feature/manifest", files=[file_change])

    with pytest.raises(GateError, match="deleted or renamed"):
        _run(api)


def test_fork_version_preserving_manifest_change_is_validated() -> None:
    api = FakeApi(
        head_ref="feature/manifest",
        head_repo="fork/repo",
        head_version="1.0.0",
        files=[{"filename": "custom_components/allpowers_ble/manifest.json"}],
    )
    api.contents[(HEAD_SHA, "custom_components/allpowers_ble/manifest.json")] = (
        json.dumps({"version": "1.0.0", "name": "Fork-edited integration metadata"})
    )

    assert _run(api)[-1] == "All required checks completed successfully."


def test_fork_cannot_use_manifest_change_to_bump_release_version() -> None:
    api = FakeApi(
        head_ref="feature/manifest",
        head_repo="fork/repo",
        files=[{"filename": "custom_components/allpowers_ble/manifest.json"}],
    )
    api.contents[(HEAD_SHA, "custom_components/allpowers_ble/manifest.json")] = (
        json.dumps({"version": "9.9.9"})
    )
    with pytest.raises(GateError, match="must preserve the integration version"):
        _run(api)


def test_fork_named_main_cannot_use_sync_release_exception() -> None:
    api = FakeApi(
        head_ref="main",
        head_repo="fork/repo",
        files=[{"filename": "custom_components/allpowers_ble/manifest.json"}],
    )
    with pytest.raises(GateError, match="must preserve the integration version"):
        _run(api)


@pytest.mark.parametrize(
    "file_change",
    [
        {"filename": "CHANGELOG.md", "status": "removed"},
        {
            "filename": "docs/renamed-changelog.md",
            "previous_filename": "CHANGELOG.md",
            "status": "renamed",
        },
        {"filename": ".release-please-manifest.json", "status": "removed"},
        {
            "filename": "docs/release-state.json",
            "previous_filename": ".release-please-manifest.json",
            "status": "renamed",
        },
    ],
)
def test_promotion_rejects_deleted_or_renamed_release_files(
    file_change: dict[str, Any],
) -> None:
    api = FakeApi(
        base_ref="main",
        head_ref="devel",
        base_version="1.2.0",
        head_version="1.2.0",
        files=[file_change],
    )

    with pytest.raises(
        GateError,
        match="is managed|was deleted or renamed",
    ):
        _run(api)


def test_preflight_and_merge_gate_share_release_metadata_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_allow_newer: list[bool] = []
    original = promotion_metadata.validate_gate_release_metadata

    def shared_policy(**kwargs: Any) -> None:
        observed_allow_newer.append(kwargs["allow_newer"])
        original(**kwargs)

    monkeypatch.setattr(
        promotion_metadata, "validate_gate_release_metadata", shared_policy
    )
    monkeypatch.setattr(merge_gate, "validate_gate_release_metadata", shared_policy)
    git_files = {
        ("base", promotion_metadata.INTEGRATION_MANIFEST): json.dumps(
            {"version": "1.2.0"}
        ),
        ("head", promotion_metadata.INTEGRATION_MANIFEST): json.dumps(
            {"version": "1.2.0"}
        ),
        ("base", promotion_metadata.RELEASE_MANIFEST): json.dumps({".": "1.2.0"}),
        ("head", promotion_metadata.RELEASE_MANIFEST): json.dumps({".": "1.2.0"}),
        ("base", promotion_metadata.CHANGELOG): f"# Changelog\n\n{_heading('1.2.0')}\n",
        ("head", promotion_metadata.CHANGELOG): f"# Changelog\n\n{_heading('1.2.0')}\n",
    }
    monkeypatch.setattr(promotion_metadata, "_changed_paths", lambda *_args: set())
    monkeypatch.setattr(
        promotion_metadata,
        "_git_text",
        lambda revision, path: git_files[(revision, path)],
    )

    promotion_metadata.validate_revisions("base", "head", "main", "devel")
    _run(FakeApi(files=[{"filename": "CHANGELOG.md"}]))

    assert observed_allow_newer == [False, True]


@pytest.mark.parametrize(
    ("base_repo", "head_repo"),
    [("owner/repo", "fork/repo"), (None, "owner/repo"), ("owner/repo", None)],
)
def test_fork_or_missing_repo_identity_cannot_use_sync_exception(
    base_repo: str | None, head_repo: str | None
) -> None:
    api = FakeApi(
        base_repo=base_repo,
        head_repo=head_repo,
        files=[{"filename": "CHANGELOG.md"}],
    )

    with pytest.raises(GateError, match="CHANGELOG.md is managed"):
        _run(api)


def test_feature_pr_keeps_normal_changelog_policy() -> None:
    api = FakeApi(
        head_ref="feature/docs",
        files=[{"filename": "README.md"}],
    )

    assert _run(api)[-1] == "All required checks completed successfully."


@pytest.mark.parametrize("filename", ["CHANGELOG.md", ".release-please-manifest.json"])
def test_feature_pr_cannot_edit_release_please_files(filename: str) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": filename}])

    with pytest.raises(GateError, match="managed by Release Please"):
        _run(api)


def test_main_branch_policy_restricts_sources_and_release_bot_identity() -> None:
    feature = FakeApi(base_ref="main", head_ref="feature/unrelated")
    with pytest.raises(GateError, match="must come from 'devel'"):
        _run(feature)

    release_pr = FakeApi(base_ref="main", head_ref="release-please--1")
    event = _event(release_pr)
    event["pull_request"]["user"] = {"login": "ordinary-user", "type": "User"}
    with pytest.raises(GateError, match="approved bot"):
        run_gate(
            event,
            release_pr,
            OWNER,
            REPO,
            log=lambda _message: None,
        )


@pytest.mark.parametrize(
    ("base_repo", "head_repo"),
    [
        (f"{OWNER}/{REPO}", f"{OWNER}/{REPO}"),
        (f"{OWNER}/{REPO}", "foreign/repo"),
        (f"{OWNER}/{REPO}", None),
        ("foreign/repo", f"{OWNER}/{REPO}"),
        (None, f"{OWNER}/{REPO}"),
    ],
)
def test_release_please_exception_requires_target_repository_identity(
    base_repo: str | None, head_repo: str | None
) -> None:
    release_pr = FakeApi(
        base_ref="main",
        head_ref="release-please--1",
        base_version="1.2.0",
        head_version="1.3.0",
        base_repo=base_repo,
        head_repo=head_repo,
        files=[
            {"filename": "CHANGELOG.md"},
            {"filename": ".release-please-manifest.json"},
            {"filename": "custom_components/allpowers_ble/manifest.json"},
        ],
    )
    release_event = _event(release_pr)
    release_event["pull_request"]["user"] = {
        "login": "release-please[bot]",
        "type": "Bot",
    }
    if base_repo == f"{OWNER}/{REPO}" and head_repo == f"{OWNER}/{REPO}":
        messages: list[str] = []
        run_gate(release_event, release_pr, OWNER, REPO, log=messages.append)
        assert messages[-1] == "All required checks completed successfully."
    else:
        with pytest.raises(GateError, match="same target repository"):
            run_gate(
                release_event,
                release_pr,
                OWNER,
                REPO,
                log=lambda _message: None,
            )
