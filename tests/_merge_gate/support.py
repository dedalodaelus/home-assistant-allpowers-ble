"""Shared fake GitHub API for merge-gate policy tests."""

from __future__ import annotations

import json
from typing import Any

from scripts.repository.automation import merge_gate
from scripts.repository.automation.merge_gate import (
    REQUIRED_CHECKS,
    REQUIRED_EVIDENCE_IDS,
    REQUIRED_WORKFLOWS,
    GateError,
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
        self.content_requests: list[tuple[str, str, str | None]] = []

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
        self.content_requests.append((path, ref, repository_full_name))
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
