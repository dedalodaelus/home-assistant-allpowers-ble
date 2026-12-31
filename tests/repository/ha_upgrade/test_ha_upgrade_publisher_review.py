"""Focused regressions for legacy publisher migration and support file integrity."""

from __future__ import annotations

from pathlib import Path

import pytest
from scripts.ha_upgrade.publisher import (
    BRANCH,
    UPGRADE_MANIFESTS,
    PublicationError,
)
from scripts.repository.ha_upgrade.support_baseline import HACS_CONFIG
from tests.repository.ha_upgrade.test_ha_upgrade_publisher import (
    APP_SLUG,
    BRANCH_SHA,
    BRANCH_TREE,
    NEW_COMMIT_SHA,
    NEW_TREE_SHA,
    MERGED_TREE_SHA,
    REPOSITORY,
    FakeGitHubAPI,
    _append_unmanaged_readme,
    _calls,
    _contents,
    _git,
    _pr_body,
    _publish,
    _write_upgrade,
)

LEGACY_PARENT_SHA = "2113ba86e81e196b7c99269d3706e2e8a25df941"
LEGACY_BRANCH_SHA = "98c6748bbb1e0b53949a8fe807f8002a7c01649b"
LEGACY_BRANCH_TREE = "a" * 40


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
    base_sha = _git(repo, "rev-parse", "HEAD")
    monkeypatch.chdir(repo)
    return repo, base_sha


def _legacy_contents() -> dict[str, bytes]:
    contents = _contents("2026.11.3")
    contents["requirements_test.txt"] = _contents("2026.11.3")["requirements_test.txt"]
    contents["requirements/ha-candidate/requirements.txt"] = (
        b"# Advisory only; requirements_test.txt remains the selected HA baseline.\n"
        b"homeassistant==2026.11.3\n"
    )
    contents["hacs.json"] = b'{"name": "ALLPOWERS BLE", "homeassistant": "2026.11.3"}\n'
    contents["README.md"] = b"Home Assistant baseline: 2026.11.3\n"
    contents["README.es.md"] = b"Base de Home Assistant: 2026.11.3\n"
    contents["docs/development.md"] = b"Selected HA baseline: 2026.11.3\n"
    contents["docs/user-guide.md"] = b"Supported Home Assistant: 2026.11.3\n"
    contents["docs/user-guide.es.md"] = b"Home Assistant compatible: 2026.11.3\n"
    contents["docs/compatibility.md"] = b"Tested HA release: 2026.11.3\n"
    return contents


def _install_actual_legacy_pr(api: FakeGitHubAPI, version: str) -> None:
    """Model PR #529's old parent/commit and preserve its PR identity."""
    parent_contents = _legacy_contents()
    parent_entries = {
        path: api._entry(content) for path, content in parent_contents.items()
    }
    for path, content in parent_contents.items():
        api.blobs[parent_entries[path]["sha"]] = content
    api.trees[LEGACY_BRANCH_TREE] = dict(parent_entries)
    api.commits[LEGACY_PARENT_SHA] = {
        "sha": LEGACY_PARENT_SHA,
        "tree": {"sha": LEGACY_BRANCH_TREE},
    }
    api.ancestors.add(LEGACY_PARENT_SHA)

    branch_contents = dict(parent_contents)
    branch_contents["requirements_test.txt"] = _contents(version)[
        "requirements_test.txt"
    ]
    branch_contents["requirements/ha-candidate/requirements.txt"] = (
        "# Advisory only; requirements_test.txt remains the selected HA baseline.\n"
        f"homeassistant=={version}\n"
    ).encode()
    branch_entries = {
        path: api._entry(content) for path, content in branch_contents.items()
    }
    for path, content in branch_contents.items():
        api.blobs[branch_entries[path]["sha"]] = content
    api.trees[BRANCH_TREE] = branch_entries
    api.branch_sha = LEGACY_BRANCH_SHA
    api.refs[BRANCH] = LEGACY_BRANCH_SHA
    api.commits[LEGACY_BRANCH_SHA] = {
        "sha": LEGACY_BRANCH_SHA,
        "author": {"login": APP_SLUG + "[bot]"},
        "parents": [{"sha": LEGACY_PARENT_SHA}],
        "commit": {
            "message": f"build: coordinate Home Assistant {version} test stack",
            "verification": {"verified": api.branch_verified},
            "tree": {"sha": BRANCH_TREE},
        },
    }
    pr = api._branch_pr(LEGACY_BRANCH_SHA)
    pr["number"] = 529
    pr["html_url"] = f"https://github.com/{REPOSITORY}/pull/529"
    pr["title"] = f"build: coordinate Home Assistant {version} test stack"
    pr["body"] = _pr_body(version, source_sha=LEGACY_PARENT_SHA)
    api.prs = [pr]


def test_actual_legacy_upgrade_pr_refreshes_with_managed_support_files(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, tested_sha = upgrade_repo
    _write_upgrade(repo, "2026.12.1")
    api = FakeGitHubAPI(tested_sha)
    _install_actual_legacy_pr(api, "2026.12.1")

    url = _publish(repo, tested_sha, api, "2026.12.1")

    assert url is not None and url.endswith("/pull/529")
    assert api.refs[BRANCH] == NEW_COMMIT_SHA
    assert api.prs[0]["number"] == 529
    assert api.prs[0]["head"]["sha"] == NEW_COMMIT_SHA
    assert api.commits[NEW_COMMIT_SHA]["parents"] == [{"sha": tested_sha}]
    published = {
        path: api.blobs[api.trees[NEW_TREE_SHA][path]["sha"]]
        for path in UPGRADE_MANIFESTS
    }
    assert published == _contents("2026.12.1")
    assert _calls(api, "POST", "pulls") == []
    assert len(_calls(api, "PATCH", f"git/refs/heads/{BRANCH}")) == 1
    assert len(_calls(api, "PATCH", "pulls/529")) == 1


def test_current_upgrade_pr_is_not_recommitted_or_updated(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch(version="2026.11.4")

    url = _publish(repo, base_sha, api, "2026.11.4")

    assert url is not None and url.endswith("/pull/17")
    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_existing_new_format_branch_rejects_unmanaged_support_edit(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch(version="2026.11.4")
    content = api.blobs[api.trees[BRANCH_TREE]["README.md"]["sha"]]
    changed = content + b"\nUnmanaged editorial change.\n"
    entry = api._entry(changed)
    api.blobs[entry["sha"]] = changed
    api.trees[BRANCH_TREE]["README.md"] = entry

    with pytest.raises(
        PublicationError,
        match="support files contain changes beyond the selected baseline",
    ):
        _publish(repo, base_sha, api, "2026.11.4")

    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_existing_new_format_branch_rejects_hacs_minimum_edit_before_api_write(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch(version="2026.11.4")
    content = api.blobs[api.trees[BRANCH_TREE][HACS_CONFIG]["sha"]]
    changed = content.replace(b'"2026.11.3"', b'"2026.11.4"')
    entry = api._entry(changed)
    api.blobs[entry["sha"]] = changed
    api.trees[BRANCH_TREE][HACS_CONFIG] = entry

    with pytest.raises(
        PublicationError,
        match="support files contain changes beyond the selected baseline",
    ):
        _publish(repo, base_sha, api, "2026.11.4")

    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_local_unmanaged_markdown_edit_is_not_included_in_automation_commit(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.5")
    _append_unmanaged_readme(repo, "editorial change")
    api = FakeGitHubAPI(base_sha)

    with pytest.raises(
        PublicationError,
        match="support files contain changes beyond the selected preparation baseline",
    ):
        _publish(repo, base_sha, api, "2026.11.5")

    assert api.events == []


def test_local_unmanaged_requirement_edit_is_rejected_before_github_calls(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.5")
    requirements = repo / "requirements_test.txt"
    requirements.write_text(
        requirements.read_text(encoding="utf-8").replace(
            "ruff==0.17.6", "ruff==0.17.5"
        ),
        encoding="utf-8",
    )
    api = FakeGitHubAPI(base_sha)

    with pytest.raises(
        PublicationError,
        match="requirements_test.txt contains changes outside the managed HA test stack",
    ):
        _publish(repo, base_sha, api, "2026.11.5")

    assert api.events == []


def test_existing_new_format_branch_rejects_unmanaged_requirement_edit(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch(version="2026.11.4")
    content = api.blobs[api.trees[BRANCH_TREE]["requirements_test.txt"]["sha"]]
    changed = content.replace(b"ruff==0.17.6", b"ruff==0.17.5")
    entry = api._entry(changed)
    api.blobs[entry["sha"]] = changed
    api.trees[BRANCH_TREE]["requirements_test.txt"] = entry

    with pytest.raises(
        PublicationError,
        match="automation branch requirements contains changes outside the managed HA test stack",
    ):
        _publish(repo, base_sha, api, "2026.11.4")

    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_local_stale_support_document_is_refused_before_github_calls(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.5")
    readme = repo / "README.md"
    readme.write_text(
        readme.read_text(encoding="utf-8").replace("2026.11.5", "2026.11.4", 1),
        encoding="utf-8",
    )
    api = FakeGitHubAPI(base_sha)

    with pytest.raises(
        PublicationError,
        match="support files contain changes beyond the selected preparation baseline",
    ):
        _publish(repo, base_sha, api, "2026.11.5")

    assert api.events == []


def test_agent_commit_on_existing_pr_is_preserved_and_reported(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.5")
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch()
    agent_sha = "a" * 40
    agent_tree_sha = "b" * 40
    agent_file = b"agent regression fix\n"
    agent_entry = api._entry(agent_file)
    api.blobs[agent_entry["sha"]] = agent_file
    api.trees[agent_tree_sha] = {
        **api.trees[BRANCH_TREE],
        "tests/repository/ha_upgrade/test_agent_fix.py": agent_entry,
    }
    api.commits[agent_sha] = {
        "sha": agent_sha,
        "author": {"login": "maintainer"},
        "parents": [{"sha": BRANCH_SHA}],
        "commit": {
            "message": "test: cover prepared proposal CI failure",
            "verification": {"verified": True},
            "tree": {"sha": agent_tree_sha},
        },
    }
    api.branch_sha = agent_sha
    api.refs[BRANCH] = agent_sha
    api.prs[0]["head"]["sha"] = agent_sha

    with pytest.raises(
        PublicationError,
        match=r"not authored by the configured bot; preserving existing upgrade PR .*pull/17",
    ):
        _publish(repo, base_sha, api, "2026.11.5")

    assert api.refs[BRANCH] == agent_sha
    assert api.prs[0]["head"]["sha"] == agent_sha
    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_merged_upgrade_with_retained_bot_branch_is_a_noop(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, parent_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    _append_unmanaged_readme(repo, "independent change\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "merge coordinated upgrade")
    merged_sha = _git(repo, "rev-parse", "HEAD")
    api = FakeGitHubAPI(parent_sha)
    api.install_existing_branch(version="2026.11.4", with_pr=False)
    api.advance_devel(merged_sha, "2026.11.4", readme="independent change\n")

    result = _publish(repo, merged_sha, api, "2026.11.4")

    assert result is None
    assert api.refs["devel"] == merged_sha
    assert api.refs[BRANCH] == BRANCH_SHA
    assert api.prs == []
    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "POST", "git/blobs") == []
    assert _calls(api, "POST", "git/trees") == []
    assert _calls(api, "POST", "pulls") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_merged_noop_then_subsequent_upgrade_reuses_cleaned_pr_lifecycle(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, initial_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = FakeGitHubAPI(initial_sha)

    first_url = _publish(repo, initial_sha, api, "2026.11.4")
    assert first_url is not None and first_url.endswith("/pull/17")
    first_commit = api.refs[BRANCH]
    first_tree = api.commits[first_commit]["commit"]["tree"]["sha"]

    agent_sha = "a" * 40
    agent_tree = "b" * 40
    agent_path = "tests/repository/ha_upgrade/test_agent_upgrade_fix.py"
    agent_entry = api._entry(b"agent fix\n")
    api.blobs[agent_entry["sha"]] = b"agent fix\n"
    agent_entries = dict(api.trees[first_tree])
    agent_entries[agent_path] = agent_entry
    api.trees[agent_tree] = agent_entries
    api.commits[agent_sha] = {
        "sha": agent_sha,
        "author": {"login": "maintainer"},
        "parents": [{"sha": first_commit}],
        "commit": {
            "message": "test: cover prepared upgrade failure",
            "verification": {"verified": True},
            "tree": {"sha": agent_tree},
        },
    }
    api.branch_sha = agent_sha
    api.refs[BRANCH] = agent_sha
    api.prs[0]["head"]["sha"] = agent_sha

    _write_upgrade(repo, "2026.11.4")
    (repo / agent_path).parent.mkdir(parents=True, exist_ok=True)
    (repo / agent_path).write_bytes(b"agent fix\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "merge agent-assisted coordinated baseline")
    merged_sha = _git(repo, "rev-parse", "HEAD")
    _advance_api_to_local_source(api, repo, merged_sha)
    api.prs.clear()

    writes_before_noop = len(
        [event for event in api.events if event[0] in {"POST", "PATCH", "DELETE"}]
    )
    with pytest.raises(PublicationError, match="not authored by the configured bot"):
        _publish(repo, merged_sha, api, "2026.11.4")

    writes_after_noop = len(
        [event for event in api.events if event[0] in {"POST", "PATCH", "DELETE"}]
    )
    assert writes_after_noop == writes_before_noop
    assert api.refs["devel"] == merged_sha
    assert api.refs[BRANCH] == agent_sha
    assert api.trees[agent_tree][agent_path] == agent_entry
    assert api.prs == []

    api.request("DELETE", f"git/refs/heads/{BRANCH}")

    _write_upgrade(repo, "2026.11.5")
    next_url = _publish(repo, merged_sha, api, "2026.11.5")

    assert next_url is not None and next_url.endswith("/pull/18")
    next_commit_sha = api.refs[BRANCH]
    next_tree_sha = api.commits[next_commit_sha]["commit"]["tree"]["sha"]
    next_payload = _calls(api, "POST", "git/commits")[-1][2]
    assert next_payload["parents"] == [merged_sha]
    assert next_commit_sha != first_commit
    assert next_tree_sha != first_tree
    assert api.commits[first_commit]["commit"]["tree"]["sha"] == first_tree
    assert {
        path: api.blobs[api.trees[next_tree_sha][path]["sha"]]
        for path in UPGRADE_MANIFESTS
    } == _contents("2026.11.5")
    assert api.prs[0]["number"] == 18
    assert api.prs[0]["head"]["sha"] == next_commit_sha
    assert api.prs[0]["body"] == _pr_body("2026.11.5", source_sha=merged_sha)


def _advance_api_to_local_source(
    api: FakeGitHubAPI, repo: Path, source_sha: str
) -> None:
    """Make the fake devel tree exactly match a locally simulated merge."""
    paths = _git(repo, "ls-tree", "-r", "--name-only", source_sha).splitlines()
    contents = {path: (repo / path).read_bytes() for path in paths}
    entries = {path: api._entry(data) for path, data in contents.items()}
    api.base_contents = contents
    for path, entry in entries.items():
        api.blobs[entry["sha"]] = contents[path]
    api.trees[MERGED_TREE_SHA] = entries
    api.commits[source_sha] = {
        "sha": source_sha,
        "tree": {"sha": MERGED_TREE_SHA},
    }
    api.ancestors.add(source_sha)
    api.base_sha = source_sha
    api.base_tree_sha = MERGED_TREE_SHA
    api.refs["devel"] = source_sha
