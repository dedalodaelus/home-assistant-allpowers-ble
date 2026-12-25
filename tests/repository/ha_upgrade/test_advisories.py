"""Stateful tests for validating and reconciling HA advisory proposals."""

from __future__ import annotations

import base64
from copy import deepcopy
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
BASE_SHA = "c" * 40
UPGRADE_HEAD_SHA = "e" * 40


class AdvisoryGitHub:
    """Minimal stateful API fake modeling PRs, trees, blobs, and close calls."""

    def __init__(self) -> None:
        self.proposals: list[dict[str, Any]] = []
        self.files: dict[int, list[dict[str, str]]] = {}
        self.blobs: dict[str, bytes] = {}
        self.trees: dict[str, dict[str, Any]] = {}
        self.commit_trees: dict[str, str] = {}
        self.proposal_blob_shas: set[str] = set()
        self.proposal_blob_reads: dict[str, int] = {}
        self.events: list[tuple[str, str, dict[str, object] | None]] = []
        self.merged_pr = self._upgrade_pr(900, "2026.12.1")
        self.gate_conclusion: str | None = "success"
        self.selected_version = "2026.12.1"
        self.devel_sha = BASE_SHA
        self.on_candidate_blob_read: Any = None
        self.devel_ref_reads = 0
        self.on_devel_ref_read: Any = None
        self._set_devel_baseline(self.selected_version)
        self._set_upgrade_head(self.selected_version)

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
                "sha": UPGRADE_HEAD_SHA,
                "repo": {"full_name": REPOSITORY},
            },
            "base": {"ref": "devel", "repo": {"full_name": REPOSITORY}},
        }

    def _set_devel_baseline(self, version: str, *, sha: str | None = None) -> None:
        content = (
            "# BEGIN HA TEST STACK\n"
            f"homeassistant=={version}\n"
            f"pytest-homeassistant[bluetooth]=={version}\n"
            "# END HA TEST STACK\n"
        ).encode()
        blob_sha = f"{100 + len(self.blobs):040x}"
        tree_sha = f"{100 + len(self.trees):040x}"
        self.blobs[blob_sha] = content
        self.trees[tree_sha] = {
            "sha": tree_sha,
            "truncated": False,
            "tree": [
                {
                    "path": "requirements_test.txt",
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob_sha,
                }
            ],
        }
        self.devel_sha = sha or self.devel_sha
        self.commit_trees[self.devel_sha] = tree_sha

    def _set_upgrade_head(self, version: str, *, sha: str = UPGRADE_HEAD_SHA) -> None:
        content = (
            "# BEGIN HA TEST STACK (managed by scripts/sync_ha_test_deps.py)\n"
            f"homeassistant=={version}\n"
            f"pytest-homeassistant[bluetooth]=={version}\n"
            "# END HA TEST STACK\n"
        ).encode()
        blob_sha = f"{20000 + len(self.blobs):040x}"
        tree_sha = f"{20000 + len(self.trees):040x}"
        self.blobs[blob_sha] = content
        self.trees[tree_sha] = {
            "sha": tree_sha,
            "truncated": False,
            "tree": [
                {
                    "path": "requirements_test.txt",
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob_sha,
                }
            ],
        }
        self.commit_trees[sha] = tree_sha
        self.merged_pr["head"]["sha"] = sha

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
        self.proposal_blob_shas.add(blob_sha)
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
            return deepcopy([pr for pr in self.proposals if pr["state"] == state])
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
                return deepcopy(self.merged_pr)
            return deepcopy(next(pr for pr in self.proposals if pr["number"] == number))
        if method == "GET" and "/check-runs" in parsed.path:
            head_sha = parsed.path.split("/")[1]
            if self.gate_conclusion is None:
                return {"check_runs": []}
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
            self.devel_ref_reads += 1
            if self.on_devel_ref_read is not None:
                self.on_devel_ref_read(self.devel_ref_reads)
            return {"object": {"sha": self.devel_sha}}
        if method == "GET" and parsed.path.startswith("git/commits/"):
            sha = parsed.path.rsplit("/", 1)[1]
            if sha not in self.commit_trees:
                raise AssertionError(f"unknown immutable commit {sha}")
            return {
                "sha": sha,
                "tree": {"sha": self.commit_trees[sha]},
            }
        if method == "GET" and parsed.path.startswith("git/trees/"):
            sha = parsed.path.rsplit("/", 1)[1]
            tree = self.trees[sha]
            if "tree" in tree:
                return tree
            raise AssertionError(f"missing tree response for {sha}")
        if method == "GET" and parsed.path.startswith("git/blobs/"):
            sha = parsed.path.rsplit("/", 1)[1]
            if sha in self.proposal_blob_shas:
                count = self.proposal_blob_reads.get(sha, 0) + 1
                self.proposal_blob_reads[sha] = count
                if self.on_candidate_blob_read is not None:
                    self.on_candidate_blob_read(sha, count)
            return {
                "encoding": "base64",
                "content": base64.b64encode(self.blobs[sha]).decode(),
            }
        if method == "PATCH" and parsed.path.startswith("pulls/"):
            number = int(parsed.path.rsplit("/", 1)[1])
            proposal = next(pr for pr in self.proposals if pr["number"] == number)
            proposal["state"] = str((payload or {})["state"])
            return deepcopy(proposal)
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
        self.fail_advisory_read = False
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
            if self.fail_advisory_read:
                self.events.append((method, path, payload))
                raise PublicationError("simulated advisory read failure")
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


def test_advisory_read_failure_precedes_all_publisher_writes(
    publisher_upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = publisher_upgrade_repo
    _write_upgrade(repo, "2026.12.1")
    api = PublisherAdvisoryGitHub(base_sha)
    api.fail_advisory_read = True

    with pytest.raises(PublicationError, match="advisory read failure"):
        _publish(repo, base_sha, api, "2026.12.1")

    assert api.branch_sha is None
    assert api.prs == []
    assert not [event for event in api.events if event[0] in {"POST", "PATCH"}]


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


def test_reconciliation_accepts_versioned_ref_only_when_it_matches_pins() -> None:
    api = AdvisoryGitHub()
    api.add_proposal(34, "2026.12.0")
    api.merged_pr["head"]["ref"] = "automation/ha-stack-upgrades/2026.12.1"

    reconcile_merged_upgrade(api, 900, APP_SLUG)
    assert api.proposals[0]["state"] == "closed"

    mismatch = AdvisoryGitHub()
    mismatch.add_proposal(35, "2026.12.0")
    mismatch.merged_pr["head"]["ref"] = "automation/ha-stack-upgrades/2026.12.2"
    with pytest.raises(PublicationError, match="ref does not match"):
        reconcile_merged_upgrade(mismatch, 900, APP_SLUG)
    assert mismatch.proposals[0]["state"] == "open"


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
    api._set_devel_baseline("2026.11.3", sha="9" * 40)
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


def test_missing_merge_gate_cannot_close_an_obsolete_proposal() -> None:
    api = AdvisoryGitHub()
    api.add_proposal(51, "2026.12.0")
    api.gate_conclusion = None

    with pytest.raises(PublicationError, match="has no Merge gate result"):
        reconcile_merged_upgrade(api, 900, APP_SLUG)
    assert api.proposals[0]["state"] == "open"
    assert not [event for event in api.events if event[0] == "PATCH"]


def test_renamed_merged_pr_cannot_authorize_a_different_head_selection() -> None:
    api = AdvisoryGitHub()
    api.add_proposal(60, "2026.12.0")
    api._set_upgrade_head("2026.12.0", sha="2" * 40)

    with pytest.raises(PublicationError, match="title does not match"):
        reconcile_merged_upgrade(api, 900, APP_SLUG)

    assert api.proposals[0]["state"] == "open"
    assert not [event for event in api.events if event[0] == "PATCH"]


def _revise_proposal_head(api: AdvisoryGitHub, number: int, version: str) -> None:
    proposal = next(item for item in api.proposals if item["number"] == number)
    head_sha = f"{number + 9000:040x}"
    blob_sha = f"{number + 10000:040x}"
    tree_sha = f"{number + 11000:040x}"
    api.blobs[blob_sha] = f"homeassistant=={version}\n".encode()
    api.proposal_blob_shas.add(blob_sha)
    api.trees[tree_sha] = {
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
    api.commit_trees[head_sha] = tree_sha
    proposal["head"]["sha"] = head_sha


@pytest.mark.parametrize("change", ["newer", "ineligible"])
def test_changed_proposal_snapshot_is_not_closed(change: str) -> None:
    api = AdvisoryGitHub()
    api.add_proposal(61, "2026.12.0")
    proposal = api.proposals[0]
    original_blob_sha = next(iter(api.proposal_blob_shas))

    def update_during_revalidation(sha: str, count: int) -> None:
        if sha != original_blob_sha or count != 2:
            return
        if change == "newer":
            _revise_proposal_head(api, 61, "2026.12.2")
        else:
            proposal["labels"] = [{"name": "dependencies"}]

    api.on_candidate_blob_read = update_during_revalidation

    messages = reconcile_merged_upgrade(api, 900, APP_SLUG)

    assert proposal["state"] == "open"
    assert any("changed advisory proposal #61" in item for item in messages)
    assert not [event for event in api.events if event[0] == "PATCH"]


def test_devel_commit_change_during_revalidation_prevents_closure() -> None:
    api = AdvisoryGitHub()
    api.add_proposal(62, "2026.12.0")
    proposal_blob_sha = next(iter(api.proposal_blob_shas))

    def move_devel_during_revalidation(sha: str, count: int) -> None:
        if sha == proposal_blob_sha and count == 2:
            api._set_devel_baseline("2026.12.2", sha="9" * 40)

    api.on_candidate_blob_read = move_devel_during_revalidation

    with pytest.raises(PublicationError, match="devel baseline changed"):
        reconcile_merged_upgrade(api, 900, APP_SLUG)

    assert api.proposals[0]["state"] == "open"
    assert not [event for event in api.events if event[0] == "PATCH"]


def test_proposal_update_during_final_devel_check_is_seen_before_close() -> None:
    api = AdvisoryGitHub()
    api.add_proposal(66, "2026.12.0")

    def update_during_final_devel_check(read_count: int) -> None:
        if read_count == 2:
            _revise_proposal_head(api, 66, "2026.12.2")
            api.on_devel_ref_read = None

    api.on_devel_ref_read = update_during_final_devel_check

    messages = reconcile_merged_upgrade(api, 900, APP_SLUG)

    assert api.proposals[0]["state"] == "open"
    assert any("changed advisory proposal #66" in item for item in messages)
    assert not [event for event in api.events if event[0] == "PATCH"]


class WriteOnlyAdvisoryAPI:
    """Credential-bound test double that rejects any non-PATCH request."""

    def __init__(self, state: AdvisoryGitHub) -> None:
        self.state = state
        self.events: list[tuple[str, str, dict[str, object] | None]] = []

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        *,
        missing_ok: bool = False,
    ) -> object | None:
        assert method == "PATCH"
        self.events.append((method, path, payload))
        number = int(path.rsplit("/", 1)[1])
        proposal = next(
            item for item in self.state.proposals if item["number"] == number
        )
        proposal["state"] = str((payload or {})["state"])
        return deepcopy(proposal)


def test_reconciliation_uses_separate_read_and_write_clients() -> None:
    read_api = AdvisoryGitHub()
    read_api.add_proposal(63, "2026.12.0")
    read_api.add_proposal(64, "2026.12.2")
    write_api = WriteOnlyAdvisoryAPI(read_api)

    reconcile_merged_upgrade(read_api, 900, APP_SLUG, write_api=write_api)

    assert read_api.proposals[0]["state"] == "closed"
    assert read_api.proposals[1]["state"] == "open"
    assert not [event for event in read_api.events if event[0] == "PATCH"]
    assert [event[1] for event in write_api.events] == ["pulls/63"]


def test_deleted_fork_dependabot_history_is_ignored_before_repo_dereference() -> None:
    api = AdvisoryGitHub()
    api.add_proposal(65, "2026.12.0", state="closed")
    api.proposals[0]["head"]["repo"] = None

    assert list_advisory_proposals(api, state="closed") == []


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
    steps = job["steps"]
    smoke_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Smoke test reconciliation imports without site packages"
    )
    token_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Mint scoped GitHub App token"
    )
    assert "python -S" in steps[smoke_index]["run"]
    assert smoke_index < token_index
