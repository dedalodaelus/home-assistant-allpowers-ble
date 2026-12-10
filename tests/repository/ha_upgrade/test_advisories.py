"""Stateful tests for validating and reconciling HA advisory proposals."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
import yaml

from scripts.ha_upgrade.advisories import (
    CANDIDATE_PATH,
    REPOSITORY,
    describe_proposals,
    list_advisory_proposals,
    reconcile_merged_upgrade,
)
from scripts.ha_upgrade.github import PublicationError
from tests.repository.ha_upgrade.test_ha_upgrade_publisher import (
    REPOSITORY as PUBLISHER_REPOSITORY,
    FakeGitHubAPI,
    _contents,
    _git,
    _publish,
    _write_upgrade,
)

APP_SLUG = "allpowers-upgrade-bot"
TREE_SHA = "a" * 40
HEAD_SHA = "b" * 40
BASE_SHA = "c" * 40
BLOB_SHA = "d" * 40


class AdvisoryGitHub:
    """Minimal stateful API fake modeling PRs, trees, blobs, and close calls."""

    def __init__(self) -> None:
        self.proposals: list[dict[str, Any]] = []
        self.files: dict[int, list[dict[str, str]]] = {}
        self.blobs: dict[str, bytes] = {}
        self.trees: dict[str, dict[str, Any]] = {}
        self.commit_trees: dict[str, str] = {}
        self.events: list[tuple[str, str, dict[str, object] | None]] = []
        self.merged_pr = self._upgrade_pr(900, "2026.12.1")
        self.gate_conclusion = "success"
        self.selected_version = "2026.12.1"
        self._set_devel_baseline(self.selected_version)

    @staticmethod
    def _upgrade_pr(number: int, version: str) -> dict[str, Any]:
        return {
            "number": number,
            "state": "closed",
            "merged": True,
            "merged_at": "2026-12-10T12:00:00Z",
            "title": f"build: coordinate Home Assistant {version} test stack",
            "user": {"login": f"{APP_SLUG}[bot]"},
            "head": {
                "ref": "automation/ha-stack-upgrade",
                "sha": "e" * 40,
                "repo": {"full_name": REPOSITORY},
            },
            "base": {"ref": "devel", "repo": {"full_name": REPOSITORY}},
        }

    def _set_devel_baseline(self, version: str) -> None:
        content = (
            "# BEGIN HA TEST STACK\n"
            f"homeassistant=={version}\n"
            f"pytest-homeassistant[bluetooth]=={version}\n"
            "# END HA TEST STACK\n"
        ).encode()
        self.blobs[BLOB_SHA] = content
        self.trees[TREE_SHA] = {
            "sha": TREE_SHA,
            "truncated": False,
            "tree": [
                {
                    "path": "requirements_test.txt",
                    "mode": "100644",
                    "type": "blob",
                    "sha": BLOB_SHA,
                }
            ],
        }

    def add_proposal(
        self,
        number: int,
        version: str,
        *,
        state: str = "open",
        author: str = "dependabot[bot]",
        base: str = "devel",
        repository: str = REPOSITORY,
        labels: list[str] | None = None,
        paths: list[str] | None = None,
    ) -> None:
        head_sha = f"{number:040x}"
        blob_sha = f"{number + 1000:040x}"
        tree_sha = f"{number + 2000:040x}"
        content = (
            "# Advisory only; requirements_test.txt remains authoritative.\n"
            f"homeassistant=={version}\n"
        ).encode()
        self.blobs[blob_sha] = content
        proposal_tree = {
            "sha": tree_sha,
            "truncated": False,
            "tree": [
                {
                    "path": CANDIDATE_PATH,
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob_sha,
                }
            ],
        }
        self.trees[tree_sha] = proposal_tree
        self.commit_trees[head_sha] = tree_sha
        self.proposals.append(
            {
                "number": number,
                "state": state,
                "user": {"login": author},
                "head": {"sha": head_sha, "repo": {"full_name": repository}},
                "base": {"ref": base, "repo": {"full_name": REPOSITORY}},
                "labels": [
                    {"name": label} for label in (labels or ["ha-version-proposal"])
                ],
                "html_url": f"https://github.com/{REPOSITORY}/pull/{number}",
            }
        )
        self.trees[head_sha] = proposal_tree
        self.files[number] = [
            {"filename": path, "status": "modified"}
            for path in (paths or [CANDIDATE_PATH])
        ]

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        *,
        missing_ok: bool = False,
    ) -> object | None:
        self.events.append((method, path, payload))
        parsed = urlparse(path)
        if method == "GET" and parsed.path == "pulls":
            state = parse_qs(parsed.query).get("state", ["open"])[0]
            return [pr for pr in self.proposals if pr["state"] == state]
        if (
            method == "GET"
            and parsed.path.startswith("pulls/")
            and parsed.path.endswith("/files")
        ):
            number = int(parsed.path.split("/")[1])
            return self.files[number]
        if method == "GET" and parsed.path.startswith("pulls/"):
            number = int(parsed.path.rsplit("/", 1)[1])
            if number == self.merged_pr["number"]:
                return self.merged_pr
            return next(pr for pr in self.proposals if pr["number"] == number)
        if method == "GET" and "/check-runs" in parsed.path:
            head_sha = parsed.path.split("/")[1]
            return {
                "check_runs": [
                    {
                        "name": "Gate all required checks",
                        "head_sha": head_sha,
                        "status": "completed",
                        "conclusion": self.gate_conclusion,
                        "started_at": "2026-12-10T12:00:00Z",
                    }
                ]
            }
        if method == "GET" and parsed.path == "git/ref/heads/devel":
            return {"object": {"sha": BASE_SHA}}
        if method == "GET" and parsed.path.startswith("git/commits/"):
            sha = parsed.path.rsplit("/", 1)[1]
            return {
                "sha": sha,
                "tree": {"sha": self.commit_trees.get(sha, TREE_SHA)},
            }
        if method == "GET" and parsed.path.startswith("git/trees/"):
            sha = parsed.path.rsplit("/", 1)[1]
            tree = self.trees[sha]
            if "tree" in tree:
                return tree
            raise AssertionError(f"missing tree response for {sha}")
        if method == "GET" and parsed.path.startswith("git/blobs/"):
            sha = parsed.path.rsplit("/", 1)[1]
            return {
                "encoding": "base64",
                "content": base64.b64encode(self.blobs[sha]).decode(),
            }
        if method == "PATCH" and parsed.path.startswith("pulls/"):
            number = int(parsed.path.rsplit("/", 1)[1])
            proposal = next(pr for pr in self.proposals if pr["number"] == number)
            proposal["state"] = str((payload or {})["state"])
            return proposal
        raise AssertionError(f"unexpected API request {method} {path}")


class PublisherAdvisoryGitHub(FakeGitHubAPI):
    """Publisher fake extended with one read-only advisory proposal."""

    def __init__(self, base_sha: str) -> None:
        super().__init__(base_sha)
        self.advisory_sha = "a1" * 20
        self.advisory_tree_sha = "b2" * 20
        self.advisory_blob_sha = "c3" * 20
        self.advisory_content = (
            b"# Advisory only; requirements_test.txt remains authoritative.\n"
            b"homeassistant==2026.12.0\n"
        )
        self.blobs[self.advisory_blob_sha] = self.advisory_content
        self.advisory_pr = {
            "number": 78,
            "state": "open",
            "html_url": f"https://github.com/{PUBLISHER_REPOSITORY}/pull/78",
            "user": {"login": "dependabot[bot]"},
            "head": {
                "sha": self.advisory_sha,
                "repo": {"full_name": PUBLISHER_REPOSITORY},
            },
            "base": {
                "ref": "devel",
                "repo": {"full_name": PUBLISHER_REPOSITORY},
            },
            "labels": [{"name": "ha-version-proposal"}],
        }

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        *,
        missing_ok: bool = False,
    ) -> object | None:
        parsed = urlparse(path)
        if method == "GET" and parsed.path == "pulls" and "head=" not in path:
            return [self.advisory_pr]
        if method == "GET" and parsed.path == "pulls/78/files":
            return [{"filename": CANDIDATE_PATH, "status": "modified"}]
        if method == "GET" and parsed.path == f"git/commits/{self.advisory_sha}":
            return {
                "sha": self.advisory_sha,
                "tree": {"sha": self.advisory_tree_sha},
            }
        if method == "GET" and parsed.path == f"git/trees/{self.advisory_tree_sha}":
            return {
                "sha": self.advisory_tree_sha,
                "truncated": False,
                "tree": [
                    {
                        "path": CANDIDATE_PATH,
                        "mode": "100644",
                        "type": "blob",
                        "sha": self.advisory_blob_sha,
                    }
                ],
            }
        return super().request(method, path, payload, missing_ok=missing_ok)


@pytest.fixture
def publisher_upgrade_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, str]:
    repo = tmp_path / "publisher-repo"
    repo.mkdir()
    _git(repo, "init", "-b", "devel")
    _git(repo, "config", "user.name", "Upgrade test")
    _git(repo, "config", "user.email", "upgrade@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")
    for path, content in _contents("2026.11.3").items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")
    base_sha = _git(repo, "rev-parse", "HEAD")
    monkeypatch.chdir(repo)
    return repo, base_sha


def test_advisory_discovery_orders_patch_and_prerelease_versions() -> None:
    api = AdvisoryGitHub()
    api.add_proposal(1, "2026.12.0")
    api.add_proposal(2, "2026.12.1rc2")
    api.add_proposal(3, "2026.12.1")
    api.add_proposal(4, "2026.12.2")

    proposals = list_advisory_proposals(api)
    assert [str(proposal.version) for proposal in proposals] == [
        "2026.12.0",
        "2026.12.1rc2",
        "2026.12.1",
        "2026.12.2",
    ]
    summary = describe_proposals(api, "2026.12.1")
    assert "#" not in summary
    assert "2026.12.0 (potentially superseded)" in summary
    assert "2026.12.1 (same version)" in summary
    assert "2026.12.2 (newer; keep open)" in summary
    assert "selected target remains Home Assistant 2026.12.1" in summary


def test_no_advisory_proposals_is_explicit() -> None:
    api = AdvisoryGitHub()
    assert list_advisory_proposals(api) == []
    assert describe_proposals(api, "2026.12.1") == (
        "No validated open Home Assistant advisory proposals were found."
    )


def test_generated_upgrade_pr_links_only_validated_advisory_proposals(
    publisher_upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = publisher_upgrade_repo
    _write_upgrade(repo, "2026.12.1")
    api = PublisherAdvisoryGitHub(base_sha)

    _publish(repo, base_sha, api, "2026.12.1")

    body = api.prs[0]["body"]
    assert f"https://github.com/{PUBLISHER_REPOSITORY}/pull/78" in body
    assert "2026.12.0 (potentially superseded)" in body
    assert "selected target remains Home Assistant 2026.12.1" in body
    assert (
        api.prs[0]["title"] == "build: coordinate Home Assistant 2026.12.1 test stack"
    )


@pytest.mark.parametrize(
    ("kwargs", "number"),
    [
        ({"author": "someone-else"}, 11),
        ({"base": "main"}, 12),
        ({"repository": "someone/else"}, 13),
        ({"labels": ["dependencies"]}, 14),
        ({"paths": ["requirements_test.txt"]}, 15),
        ({"paths": [CANDIDATE_PATH, "README.md"]}, 16),
    ],
)
def test_unrelated_or_malformed_pull_requests_are_not_advisories(
    kwargs: dict[str, Any], number: int
) -> None:
    api = AdvisoryGitHub()
    api.add_proposal(number, "2026.12.0", **kwargs)

    assert list_advisory_proposals(api) == []


def test_already_closed_advisory_is_reported_but_not_linked_as_open() -> None:
    api = AdvisoryGitHub()
    api.add_proposal(20, "2026.12.0", state="closed")

    assert list_advisory_proposals(api) == []
    assert [
        proposal.number for proposal in list_advisory_proposals(api, state="closed")
    ] == [20]


def test_reconciliation_closes_only_obsolete_proposals_and_is_idempotent() -> None:
    api = AdvisoryGitHub()
    api.add_proposal(30, "2026.12.0")
    api.add_proposal(31, "2026.12.1")
    api.add_proposal(32, "2026.12.2")
    api.add_proposal(33, "2026.11.9", state="closed")

    first = reconcile_merged_upgrade(api, 900, APP_SLUG)
    assert api.proposals[0]["state"] == "closed"
    assert api.proposals[1]["state"] == "closed"
    assert api.proposals[2]["state"] == "open"
    assert any("Kept newer proposal #32" in message for message in first)
    assert any("Already closed obsolete proposal #33" in message for message in first)

    second = reconcile_merged_upgrade(api, 900, APP_SLUG)
    assert all(proposal["state"] == "closed" for proposal in api.proposals[:2])
    assert any("Already closed obsolete proposal #30" in message for message in second)
    assert api.proposals[2]["state"] == "open"
    assert len([event for event in api.events if event[0] == "PATCH"]) == 2


def test_unmerged_upgrade_and_mismatched_devel_baseline_cannot_close_proposals() -> (
    None
):
    api = AdvisoryGitHub()
    api.add_proposal(40, "2026.12.0")
    api.merged_pr["merged"] = False
    with pytest.raises(PublicationError, match="not confirmed merged"):
        reconcile_merged_upgrade(api, 900, APP_SLUG)
    assert api.proposals[0]["state"] == "open"

    api.merged_pr["merged"] = True
    api._set_devel_baseline("2026.11.3")
    with pytest.raises(PublicationError, match="does not match"):
        reconcile_merged_upgrade(api, 900, APP_SLUG)
    assert api.proposals[0]["state"] == "open"
    assert not [event for event in api.events if event[0] == "PATCH"]


def test_failed_merge_gate_cannot_close_an_obsolete_proposal() -> None:
    api = AdvisoryGitHub()
    api.add_proposal(50, "2026.12.0")
    api.gate_conclusion = "failure"

    with pytest.raises(PublicationError, match="Merge gate did not succeed"):
        reconcile_merged_upgrade(api, 900, APP_SLUG)
    assert api.proposals[0]["state"] == "open"
    assert not [event for event in api.events if event[0] == "PATCH"]


def test_reconciliation_workflow_uses_manual_trusted_devel_and_scoped_permissions() -> (
    None
):
    workflow_source = Path(".github/workflows/reconcile-ha-advisories.yml").read_text(
        encoding="utf-8"
    )
    workflow = yaml.safe_load(workflow_source)
    assert "pull_request_target" not in workflow
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"workflow_dispatch"}
    job = workflow["jobs"]["reconcile"]
    assert job["if"] == "github.ref == 'refs/heads/main'"
    assert job["permissions"] == {
        "contents": "read",
        "checks": "read",
        "pull-requests": "read",
    }
    assert "ref: devel" in workflow_source
    assert "permission-contents: read" in workflow_source
    assert "permission-pull-requests: write" in workflow_source
