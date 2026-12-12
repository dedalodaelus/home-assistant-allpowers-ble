"""Stateful publisher tests for explicit coordinated proposal supersession."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

import pytest
from scripts.ha_upgrade.github import PublicationError
from scripts.ha_upgrade.publisher import BRANCH, UPGRADE_MANIFESTS, publish_upgrade
from tests.repository.ha_upgrade.test_ha_upgrade_publisher import (
    APP_SLUG,
    BRANCH_SHA,
    BRANCH_TREE,
    NEW_COMMIT_SHA,
    NEW_TREE_SHA,
    REPOSITORY,
    FakeGitHubAPI,
    _git,
    _contents,
    _write_upgrade,
)


class SupersessionGitHubAPI(FakeGitHubAPI):
    """Extend the existing stateful API fake with a second publication ref."""

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        *,
        missing_ok: bool = False,
    ) -> object | None:
        self.events.append((method, path, payload))
        data = cast(dict[str, Any], payload)
        clean_path = path.split("?", 1)[0]
        if method == "GET" and clean_path.startswith("git/ref/heads/"):
            branch = clean_path.removeprefix("git/ref/heads/")
            if branch == "devel" or branch == BRANCH:
                self.events.pop()
                return super().request(method, path, payload, missing_ok=missing_ok)
            sha = self.refs.get(branch)
            if sha is None:
                if missing_ok:
                    return None
                raise AssertionError(f"unexpected missing branch {branch}")
            return {"object": {"sha": sha, "type": "commit"}}
        if method == "GET" and clean_path.startswith("git/commits/"):
            sha = clean_path.rsplit("/", 1)[1]
            commit = self.commits[sha]
            if "commit" not in commit:
                return commit
            details = commit["commit"]
            return {
                "sha": sha,
                "tree": details["tree"],
                "parents": commit.get("parents", details.get("parents", [])),
                "message": details["message"],
            }
        if (
            method == "GET"
            and clean_path.startswith("pulls/")
            and "/commits" in clean_path
        ):
            number = int(clean_path.split("/")[1])
            pr = next(item for item in self.prs if item["number"] == number)
            current = pr["head"]["sha"]
            history: list[dict[str, Any]] = []
            seen: set[str] = set()
            while current in self.commits and current not in seen:
                seen.add(current)
                commit = self.commits[current]
                history.append(commit)
                parents = commit.get(
                    "parents", commit.get("commit", {}).get("parents", [])
                )
                if not parents:
                    break
                current = parents[0]["sha"]
            return list(reversed(history))
        if method == "GET" and path.startswith("pulls?"):
            query = parse_qs(urlparse(path).query)
            head = query.get("head", [""])[0].split(":", 1)[-1]
            open_prs = [pr for pr in self.prs if pr.get("state", "open") == "open"]
            if head:
                return [pr for pr in open_prs if pr["head"]["ref"] == head]
            return open_prs
        if method == "GET" and clean_path.startswith("pulls/"):
            number = int(clean_path.rsplit("/", 1)[1])
            return next(pr for pr in self.prs if pr["number"] == number)
        if method == "GET" and clean_path.startswith("compare/"):
            parent, head = clean_path.removeprefix("compare/").split("...")
            if head in self.refs.values() and head != self.base_sha:
                branch_commit = self.commits[head]
                tree_sha = branch_commit["commit"]["tree"]["sha"]
                parent_sha = branch_commit["parents"][0]["sha"]
                parent_tree = self.commits[parent_sha]["tree"]["sha"]
                changed = [
                    {"filename": item}
                    for item in UPGRADE_MANIFESTS
                    if self.trees[tree_sha].get(item)
                    != self.trees[parent_tree].get(item)
                ]
                return {"status": "ahead", "total_commits": 1, "files": changed}
            self.events.pop()
            return super().request(method, path, payload, missing_ok=missing_ok)
        if method == "POST" and path == "git/refs":
            branch = str(data["ref"]).removeprefix("refs/heads/")
            self.refs[branch] = str(data["sha"])
            self._remember_created_commit(self.refs[branch])
            return {"ref": data["ref"], "object": {"sha": self.refs[branch]}}
        if method == "POST" and path == "pulls":
            branch = str(data["head"])
            pr = self._branch_pr(self.refs[branch])
            pr["head"]["ref"] = branch
            pr.update(
                {
                    "number": self.next_pr_number,
                    "state": "open",
                    "html_url": f"https://github.com/{REPOSITORY}/pull/{self.next_pr_number}",
                    "title": data["title"],
                    "body": data["body"],
                }
            )
            self.next_pr_number += 1
            self.prs.append(pr)
            return pr
        if method == "PATCH" and clean_path.startswith("pulls/"):
            number = int(clean_path.rsplit("/", 1)[1])
            pr = next(item for item in self.prs if item["number"] == number)
            pr.update(data)
            return pr
        if method == "PATCH" and clean_path.startswith("git/refs/heads/"):
            branch = clean_path.removeprefix("git/refs/heads/")
            self.refs[branch] = str(data["sha"])
            self._remember_created_commit(self.refs[branch])
            for pr in self.prs:
                if pr["head"]["ref"] == branch:
                    pr["head"]["sha"] = self.refs[branch]
            return {"object": {"sha": self.refs[branch]}}
        self.events.pop()
        return super().request(method, path, payload, missing_ok=missing_ok)


@pytest.fixture
def upgrade_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    repo = tmp_path / "repo"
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
    source_sha = _git(repo, "rev-parse", "HEAD")
    monkeypatch.chdir(repo)
    return repo, source_sha


def _publish_superseding(
    repo: Path, source_sha: str, api: SupersessionGitHubAPI, version: str
) -> str | None:
    assert Path.cwd() == repo
    return publish_upgrade(
        version,
        source_sha,
        REPOSITORY,
        "installation-token",
        APP_SLUG,
        supersedes_pr=17,
        api=api,
    )


def _prior_with_human_fix(api: SupersessionGitHubAPI) -> str:
    api.install_existing_branch(version="2026.12.1")
    api.prs[0]["state"] = "open"
    human_head = "d" * 40
    api.commits[human_head] = {
        "sha": human_head,
        "author": {"login": "maintainer"},
        "parents": [{"sha": BRANCH_SHA}],
        "commit": {
            "message": "fix: preserve agent-assisted diagnostics fix",
            "verification": {"verified": False},
            "tree": {"sha": BRANCH_TREE},
        },
    }
    api.refs[BRANCH] = human_head
    api.branch_sha = human_head
    api.prs[0]["head"]["sha"] = human_head
    api.next_pr_number = 18
    return human_head


def test_supersession_creates_separate_pr_and_preserves_agent_modified_proposal(
    upgrade_repo: tuple[Any, str],
) -> None:
    repo, source_sha = upgrade_repo
    _write_upgrade(repo, "2026.12.2")
    api = SupersessionGitHubAPI(source_sha)
    old_head = _prior_with_human_fix(api)
    old_pr = dict(api.prs[0])
    old_tree = dict(api.trees[BRANCH_TREE])
    version_ref = "automation/ha-stack-upgrades/2026.12.2"

    url = _publish_superseding(repo, source_sha, api, "2026.12.2")

    assert url is not None and url.endswith("/pull/18")
    assert api.refs[BRANCH] == old_head
    assert api.prs[0] == old_pr
    assert api.trees[BRANCH_TREE] == old_tree
    assert api.refs[version_ref] == NEW_COMMIT_SHA
    assert api.prs[1]["head"]["ref"] == version_ref
    assert "/pull/17" in api.prs[1]["body"]
    assert old_head in api.prs[1]["body"]
    assert api.commits[NEW_COMMIT_SHA]["parents"] == [{"sha": source_sha}]
    assert {
        path: api.blobs[api.trees[NEW_TREE_SHA][path]["sha"]]
        for path in UPGRADE_MANIFESTS
    } == _contents("2026.12.2")


def test_supersession_retry_reuses_bot_proposal_and_does_not_duplicate(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, source_sha = upgrade_repo
    _write_upgrade(repo, "2026.12.2")
    api = SupersessionGitHubAPI(source_sha)
    _prior_with_human_fix(api)

    first = _publish_superseding(repo, source_sha, api, "2026.12.2")
    first_commits = len(
        [event for event in api.events if event[0:2] == ("POST", "git/commits")]
    )
    second = _publish_superseding(repo, source_sha, api, "2026.12.2")

    assert first == second
    assert len(api.prs) == 2
    assert (
        first_commits
        == len([event for event in api.events if event[0:2] == ("POST", "git/commits")])
        == 1
    )
    assert not [event for event in api.events if event[0:2] == ("PATCH", "pulls/18")]


def test_supersession_retry_preserves_human_commit_on_new_proposal(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, source_sha = upgrade_repo
    _write_upgrade(repo, "2026.12.2")
    api = SupersessionGitHubAPI(source_sha)
    _prior_with_human_fix(api)
    _publish_superseding(repo, source_sha, api, "2026.12.2")
    branch = "automation/ha-stack-upgrades/2026.12.2"
    bot_sha = api.refs[branch]
    human_sha = "e" * 40
    bot_commit = api.commits[bot_sha]
    api.commits[human_sha] = {
        "sha": human_sha,
        "author": {"login": "maintainer"},
        "parents": [{"sha": bot_sha}],
        "commit": {
            "message": "fix: preserve review changes",
            "verification": {"verified": False},
            "tree": bot_commit["commit"]["tree"],
        },
    }
    api.refs[branch] = human_sha
    api.prs[1]["head"]["sha"] = human_sha
    previous_pr = dict(api.prs[1])
    event_start = len(api.events)

    with pytest.raises(PublicationError, match="preserving existing upgrade PR"):
        _publish_superseding(repo, source_sha, api, "2026.12.2")

    assert api.refs[branch] == human_sha
    assert api.prs[1] == previous_pr
    assert not [
        event
        for event in api.events[event_start:]
        if event[0] in {"POST", "PATCH", "DELETE"}
    ]


@pytest.mark.parametrize(
    ("version", "setup", "message"),
    [
        ("2026.12.1", {}, "newer than superseded PR"),
        ("2026.12.2", {"creator": "human"}, "PR creator mismatch"),
        ("2026.12.2", {"base": "main"}, "base branch mismatch"),
        ("2026.12.2", {"head_repo": "fork/repo"}, "head repository mismatch"),
    ],
)
def test_supersession_rejects_unsafe_prior_identity_before_mutation(
    upgrade_repo: tuple[Path, str],
    version: str,
    setup: dict[str, str],
    message: str,
) -> None:
    repo, source_sha = upgrade_repo
    _write_upgrade(repo, version)
    api = SupersessionGitHubAPI(source_sha)
    api.install_existing_branch(
        version="2026.12.1",
        creator=setup.get("creator", "github-actions[bot]"),
        base=setup.get("base", "devel"),
        head_repo=setup.get("head_repo", "allpowersai/home-assistant-allpowers-ble"),
    )
    api.prs[0]["state"] = "open"

    with pytest.raises(PublicationError, match=message):
        _publish_superseding(repo, source_sha, api, version)

    assert not [
        event for event in api.events if event[0] in {"POST", "PATCH", "DELETE"}
    ]


def test_supersession_noop_when_requested_baseline_is_already_selected(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, _ = upgrade_repo
    _write_upgrade(repo, "2026.12.2")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "select HA 2026.12.2")
    source_sha = _git(repo, "rev-parse", "HEAD")
    api = SupersessionGitHubAPI("1" * 40)
    _prior_with_human_fix(api)
    api.advance_devel(source_sha, "2026.12.2")
    api.ancestors.add("1" * 40)
    event_start = len(api.events)

    assert _publish_superseding(repo, source_sha, api, "2026.12.2") is None

    assert len(api.prs) == 1
    assert not [
        event
        for event in api.events[event_start:]
        if event[0] in {"POST", "PATCH", "DELETE"}
    ]
