"""Stateful publisher tests for explicit coordinated proposal supersession."""

from __future__ import annotations

from copy import deepcopy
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

    def __init__(self, base_sha: str) -> None:
        super().__init__(base_sha)
        self.fail_next_pr_create = False
        self.superseded_pr_reads = 0
        self.move_superseded_pr_on_second_read = False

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
            if all(pr["number"] != number for pr in self.prs):
                raise PublicationError(f"GitHub API GET {path} failed with HTTP 404")
            pr = next(pr for pr in self.prs if pr["number"] == number)
            if number == 17:
                self.superseded_pr_reads += 1
                if (
                    self.move_superseded_pr_on_second_read
                    and self.superseded_pr_reads == 2
                ):
                    pr["head"]["sha"] = "f" * 40
            return pr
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
            if branch == BRANCH:
                self.branch_sha = str(data["sha"])
            self._remember_created_commit(self.refs[branch])
            return {"ref": data["ref"], "object": {"sha": self.refs[branch]}}
        if method == "POST" and path == "pulls":
            if self.fail_next_pr_create:
                self.fail_next_pr_create = False
                raise PublicationError("simulated PR creation failure")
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
            if branch == BRANCH:
                self.branch_sha = str(data["sha"])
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
    repo: Path,
    source_sha: str,
    api: SupersessionGitHubAPI,
    version: str,
    *,
    supersedes_pr: int = 17,
) -> str | None:
    assert Path.cwd() == repo
    return publish_upgrade(
        version,
        source_sha,
        REPOSITORY,
        "installation-token",
        APP_SLUG,
        supersedes_pr=supersedes_pr,
        api=api,
    )


def _publish_normal(
    repo: Path, source_sha: str, api: SupersessionGitHubAPI, version: str
) -> str | None:
    assert Path.cwd() == repo
    return publish_upgrade(
        version,
        source_sha,
        REPOSITORY,
        "installation-token",
        APP_SLUG,
        api=api,
    )


def _prior_with_human_fix(api: SupersessionGitHubAPI) -> str:
    api.install_existing_branch(version="2026.12.1")
    api.prs[0]["state"] = "open"
    human_head = "d" * 40
    fix_bytes = b"preserved maintainer fix from the older proposal\n"
    fix_entry = FakeGitHubAPI._entry(fix_bytes)
    api.blobs[fix_entry["sha"]] = fix_bytes
    human_tree = "a" * 40
    human_entries = dict(api.trees[BRANCH_TREE])
    human_entries["tests/repository/ha_upgrade/test_retained_human_fix.py"] = fix_entry
    api.trees[human_tree] = human_entries
    api.commits[human_head] = {
        "sha": human_head,
        "author": {"login": "maintainer"},
        "parents": [{"sha": BRANCH_SHA}],
        "commit": {
            "message": "fix: preserve agent-assisted diagnostics fix",
            "verification": {"verified": False},
            "tree": {"sha": human_tree},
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
    old_pr = deepcopy(api.prs[0])
    old_tree = dict(api.trees["a" * 40])
    version_ref = "automation/ha-stack-upgrades/2026.12.2"

    url = _publish_superseding(repo, source_sha, api, "2026.12.2")

    assert url is not None and url.endswith("/pull/18")
    assert api.refs[BRANCH] == old_head
    assert api.prs[0] == old_pr
    assert api.trees["a" * 40] == old_tree
    fix_entry = old_tree["tests/repository/ha_upgrade/test_retained_human_fix.py"]
    assert (
        api.blobs[fix_entry["sha"]]
        == b"preserved maintainer fix from the older proposal\n"
    )
    assert api.refs[version_ref] == NEW_COMMIT_SHA
    assert api.prs[1]["head"]["ref"] == version_ref
    assert "/pull/17" in api.prs[1]["body"]
    assert old_head in api.prs[1]["body"]
    assert api.commits[NEW_COMMIT_SHA]["parents"] == [{"sha": source_sha}]
    assert {
        path: api.blobs[api.trees[NEW_TREE_SHA][path]["sha"]]
        for path in UPGRADE_MANIFESTS
    } == _contents("2026.12.2")
    assert (
        "tests/repository/ha_upgrade/test_retained_human_fix.py"
        not in api.trees[NEW_TREE_SHA]
    )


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


def test_normal_dispatch_rejects_downgrade_before_publication_mutations(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, _ = upgrade_repo
    _write_upgrade(repo, "2026.12.10")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "select current HA baseline")
    source_sha = _git(repo, "rev-parse", "HEAD")
    api = SupersessionGitHubAPI(source_sha)
    api.advance_devel(source_sha, "2026.12.10")
    _write_upgrade(repo, "2026.12.9")
    event_start = len(api.events)

    with pytest.raises(PublicationError, match="must not be older than devel"):
        _publish_normal(repo, source_sha, api, "2026.12.9")

    assert not [
        event
        for event in api.events[event_start:]
        if event[0] in {"POST", "PATCH", "DELETE"}
    ]


def test_normal_dispatch_equal_to_devel_baseline_is_noop(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, _ = upgrade_repo
    _write_upgrade(repo, "2026.12.10")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "select current HA baseline")
    source_sha = _git(repo, "rev-parse", "HEAD")
    api = SupersessionGitHubAPI(source_sha)
    api.advance_devel(source_sha, "2026.12.10")
    event_start = len(api.events)

    assert _publish_normal(repo, source_sha, api, "2026.12.10") is None
    assert not [
        event
        for event in api.events[event_start:]
        if event[0] in {"POST", "PATCH", "DELETE"}
    ]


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
    human_bytes = b"human fix retained on the replacement proposal\n"
    human_entry = FakeGitHubAPI._entry(human_bytes)
    api.blobs[human_entry["sha"]] = human_bytes
    human_tree = "b" * 40
    human_entries = dict(api.trees[bot_commit["commit"]["tree"]["sha"]])
    human_entries["tests/repository/ha_upgrade/test_replacement_fix.py"] = human_entry
    api.trees[human_tree] = human_entries
    api.commits[human_sha] = {
        "sha": human_sha,
        "author": {"login": "maintainer"},
        "parents": [{"sha": bot_sha}],
        "commit": {
            "message": "fix: preserve review changes",
            "verification": {"verified": False},
            "tree": {"sha": human_tree},
        },
    }
    api.refs[branch] = human_sha
    api.prs[1]["head"]["sha"] = human_sha
    previous_pr = deepcopy(api.prs[1])

    with pytest.raises(PublicationError, match="preserving existing upgrade PR"):
        _publish_superseding(repo, source_sha, api, "2026.12.2")

    assert api.refs[branch] == human_sha
    assert api.prs[1] == previous_pr
    assert (
        api.blobs[
            api.trees[human_tree][
                "tests/repository/ha_upgrade/test_replacement_fix.py"
            ]["sha"]
        ]
        == human_bytes
    )


def test_supersession_can_follow_a_resolved_versioned_proposal(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, source_sha = upgrade_repo
    _write_upgrade(repo, "2026.12.2")
    api = SupersessionGitHubAPI(source_sha)
    _prior_with_human_fix(api)

    _publish_superseding(repo, source_sha, api, "2026.12.2")
    api.prs[0]["state"] = "closed"
    old_versioned_ref = "automation/ha-stack-upgrades/2026.12.2"
    old_versioned_sha = api.refs[old_versioned_ref]
    old_versioned_pr = deepcopy(api.prs[1])
    _write_upgrade(repo, "2026.12.3")

    url = _publish_superseding(repo, source_sha, api, "2026.12.3", supersedes_pr=18)

    assert url is not None and url.endswith("/pull/19")
    assert api.refs[old_versioned_ref] == old_versioned_sha
    assert api.prs[1] == old_versioned_pr
    assert api.refs["automation/ha-stack-upgrades/2026.12.3"] != old_versioned_sha


def test_normal_dispatch_recovers_after_closed_legacy_ref_is_safely_cleaned(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, parent_sha = upgrade_repo
    human_fix = b"preserved maintainer fix from the older proposal\n"
    fix_path = "tests/repository/ha_upgrade/test_retained_human_fix.py"
    _write_upgrade(repo, "2026.12.2")
    (repo / fix_path).parent.mkdir(parents=True, exist_ok=True)
    (repo / fix_path).write_bytes(human_fix)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "merge transferred human fix")
    source_sha = _git(repo, "rev-parse", "HEAD")
    api = SupersessionGitHubAPI(parent_sha)
    api.advance_devel(source_sha, "2026.12.2")
    transferred_entry = FakeGitHubAPI._entry(human_fix)
    api.blobs[transferred_entry["sha"]] = human_fix
    api.trees[api.base_tree_sha][fix_path] = transferred_entry
    old_head = _prior_with_human_fix(api)
    api.prs[0]["state"] = "closed"
    devel_tree = api.commits[source_sha]["tree"]["sha"]
    transferred = api.trees[devel_tree][fix_path]
    assert api.blobs[transferred["sha"]] == human_fix
    api.refs.pop(BRANCH)
    api.branch_sha = None

    _write_upgrade(repo, "2026.12.3")
    url = _publish_normal(repo, source_sha, api, "2026.12.3")

    assert url is not None and url.endswith("/pull/18")
    assert api.prs[0]["state"] == "closed"
    assert api.commits[old_head]["parents"] == [{"sha": BRANCH_SHA}]
    assert (
        api.blobs[
            api.trees[api.commits[old_head]["commit"]["tree"]["sha"]][fix_path]["sha"]
        ]
        == human_fix
    )
    assert api.refs[BRANCH] == NEW_COMMIT_SHA
    assert (
        api.blobs[
            api.trees[api.commits[api.refs[BRANCH]]["commit"]["tree"]["sha"]][fix_path][
                "sha"
            ]
        ]
        == human_fix
    )


def test_versioned_publication_recovers_after_ref_creation_before_pr_creation(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, source_sha = upgrade_repo
    _write_upgrade(repo, "2026.12.2")
    api = SupersessionGitHubAPI(source_sha)
    _prior_with_human_fix(api)
    api.fail_next_pr_create = True

    with pytest.raises(PublicationError, match="simulated PR creation failure"):
        _publish_superseding(repo, source_sha, api, "2026.12.2")
    branch = "automation/ha-stack-upgrades/2026.12.2"
    orphan_sha = api.refs[branch]
    event_start = len(api.events)

    url = _publish_superseding(repo, source_sha, api, "2026.12.2")

    assert url is not None and url.endswith("/pull/18")
    assert api.refs[branch] == orphan_sha
    assert len(api.prs) == 2
    assert not [
        event
        for event in api.events[event_start:]
        if event[0:2]
        in {("POST", "git/commits"), ("PATCH", f"git/refs/heads/{branch}")}
    ]


def test_ambiguous_active_proposal_fails_without_mutating_either_pr(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, source_sha = upgrade_repo
    _write_upgrade(repo, "2026.12.2")
    api = SupersessionGitHubAPI(source_sha)
    _prior_with_human_fix(api)
    other = deepcopy(api.prs[0])
    other["number"] = 16
    other["head"]["ref"] = "automation/ha-stack-upgrades/2026.12.0"
    other["head"]["sha"] = "c" * 40
    api.prs.append(other)
    snapshots = deepcopy(api.prs)
    event_start = len(api.events)

    with pytest.raises(
        PublicationError, match="multiple coordinated upgrade proposals"
    ):
        _publish_superseding(repo, source_sha, api, "2026.12.2")

    assert api.prs == snapshots
    assert api.refs[BRANCH] == snapshots[0]["head"]["sha"]
    assert not [
        event
        for event in api.events[event_start:]
        if event[0] in {"POST", "PATCH", "DELETE"}
    ]


def test_occupied_version_ref_fails_without_mutating_existing_proposal(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, source_sha = upgrade_repo
    _write_upgrade(repo, "2026.12.2")
    api = SupersessionGitHubAPI(source_sha)
    _prior_with_human_fix(api)
    branch = "automation/ha-stack-upgrades/2026.12.2"
    api.refs[branch] = BRANCH_SHA
    previous_pr = deepcopy(api.prs[0])
    previous_refs = dict(api.refs)
    event_start = len(api.events)

    with pytest.raises(PublicationError, match="occupied version ref"):
        _publish_superseding(repo, source_sha, api, "2026.12.2")

    assert api.prs[0] == previous_pr
    assert api.refs == previous_refs
    assert not [
        event
        for event in api.events[event_start:]
        if event[0] in {"POST", "PATCH", "DELETE"}
    ]


def test_superseded_head_move_during_validation_fails_without_publication_writes(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, source_sha = upgrade_repo
    _write_upgrade(repo, "2026.12.2")
    api = SupersessionGitHubAPI(source_sha)
    old_head = _prior_with_human_fix(api)
    prior_refs = dict(api.refs)
    api.move_superseded_pr_on_second_read = True
    event_start = len(api.events)

    with pytest.raises(PublicationError, match="changed while it was being validated"):
        _publish_superseding(repo, source_sha, api, "2026.12.2")

    assert api.refs == prior_refs
    assert api.prs[0]["head"]["sha"] == "f" * 40
    assert old_head in api.commits
    assert not [
        event
        for event in api.events[event_start:]
        if event[0] in {"POST", "PATCH", "DELETE"}
    ]


@pytest.mark.parametrize("corruption", ["unverified", "mismatched-pins"])
def test_supersession_rejects_unverified_commit_or_mismatched_pins(
    upgrade_repo: tuple[Path, str], corruption: str
) -> None:
    repo, source_sha = upgrade_repo
    _write_upgrade(repo, "2026.12.2")
    api = SupersessionGitHubAPI(source_sha)
    _prior_with_human_fix(api)
    if corruption == "unverified":
        api.commits[BRANCH_SHA]["commit"]["verification"]["verified"] = False
    else:
        content = (
            b"homeassistant==2026.12.1\npytest-homeassistant[bluetooth]==2026.12.0\n"
        )
        entry = FakeGitHubAPI._entry(content)
        api.blobs[entry["sha"]] = content
        tree_sha = "e" * 40
        entries = dict(api.trees["a" * 40])
        entries["requirements_test.txt"] = entry
        api.trees[tree_sha] = entries
        api.commits["d" * 40]["commit"]["tree"]["sha"] = tree_sha
    previous_pr = deepcopy(api.prs[0])
    previous_refs = dict(api.refs)
    event_start = len(api.events)

    with pytest.raises(PublicationError):
        _publish_superseding(repo, source_sha, api, "2026.12.2")

    assert api.prs[0] == previous_pr
    assert api.refs == previous_refs
    assert not [
        event
        for event in api.events[event_start:]
        if event[0] in {"POST", "PATCH", "DELETE"}
    ]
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
        creator=setup.get("creator", APP_SLUG + "[bot]"),
        base=setup.get("base", "devel"),
        head_repo=setup.get("head_repo", REPOSITORY),
    )
    api.prs[0]["state"] = "open"

    with pytest.raises(PublicationError, match=message):
        _publish_superseding(repo, source_sha, api, version)

    assert not [
        event for event in api.events if event[0] in {"POST", "PATCH", "DELETE"}
    ]


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("missing", "pulls/404 failed with HTTP 404"),
        ("closed", "must be open and unmerged"),
        ("merged", "must be open and unmerged"),
        ("unrecognized-ref", "does not use a recognized upgrade ref"),
        ("stale-ref", "head and upgrade ref do not match"),
    ],
)
def test_supersession_rejects_ineligible_prior_pr_without_writes(
    upgrade_repo: tuple[Path, str], case: str, message: str
) -> None:
    repo, source_sha = upgrade_repo
    _write_upgrade(repo, "2026.12.2")
    api = SupersessionGitHubAPI(source_sha)
    human_head = _prior_with_human_fix(api)
    supersedes_pr = 17
    if case == "missing":
        supersedes_pr = 404
    elif case == "closed":
        api.prs[0]["state"] = "closed"
    elif case == "merged":
        api.prs[0]["merged"] = True
    elif case == "unrecognized-ref":
        api.refs["feature/unrelated"] = human_head
        api.prs[0]["head"]["ref"] = "feature/unrelated"
    else:
        api.refs[BRANCH] = BRANCH_SHA
        api.branch_sha = BRANCH_SHA
    previous_prs = deepcopy(api.prs)
    previous_refs = dict(api.refs)
    event_start = len(api.events)

    with pytest.raises(PublicationError, match=message):
        _publish_superseding(
            repo, source_sha, api, "2026.12.2", supersedes_pr=supersedes_pr
        )

    assert api.prs == previous_prs
    assert api.refs == previous_refs
    assert not [
        event
        for event in api.events[event_start:]
        if event[0] in {"POST", "PATCH", "DELETE"}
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
