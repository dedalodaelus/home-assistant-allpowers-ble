"""Validate the existing automation commit and pull request before updates."""

from __future__ import annotations

import re
from pathlib import Path

from scripts.ha_upgrade.github import (
    GitHubAPIProtocol,
    PublicationError,
    _api_object,
    _blob_text,
    _leaf_entries,
    _list,
    _object,
    _pr_url,
    _sha,
    _tree,
)
from scripts._shared.git import run_git_process
from scripts.repository.ha_upgrade.support_baseline import (
    CANDIDATE_REQUIREMENTS,
    SUPPORT_PATHS,
    has_managed_support_schema,
    synchronize_support_texts,
)
from scripts.repository.ha_upgrade.sync_ha_test_deps import (
    SyncError,
    unmanaged_requirements_text,
)


def preserved_existing_pr_error(
    error: PublicationError, existing_pr: dict[str, object]
) -> PublicationError:
    """Explain that a rejected remote branch and its existing PR remain untouched."""
    pr_url = _pr_url(existing_pr)
    return PublicationError(
        f"{error}; preserving existing upgrade PR {pr_url}. "
        "Resolve the existing branch with the maintainer; the publisher will not reset it."
    )


def existing_upgrade_tree_matches(
    prior_commit: dict[str, object] | None,
    prior_version: str | None,
    prior_parent_sha: str | None,
    version: str,
    tree_sha: str,
    source_sha: str,
) -> bool:
    """Return whether the existing bot proposal is the exact current proposal."""
    if prior_commit is None or prior_version != version or prior_parent_sha is None:
        return False
    prior_tree = _sha(
        _object(prior_commit.get("tree"), "automation commit tree").get("sha"),
        "automation tree",
    )
    return prior_parent_sha == source_sha and prior_tree == tree_sha


def require_preparation_checkout(source_sha: str) -> None:
    """Require local generation data to be based on the recorded source SHA."""
    result = run_git_process(
        ["rev-parse", "HEAD"], cwd=Path.cwd(), check=True, text=True, timeout=5
    )
    if not isinstance(result.stdout, str):
        raise PublicationError("Git returned a non-text HEAD SHA")
    head_sha = _sha(result.stdout.strip(), "checked-out HEAD")
    if head_sha != source_sha:
        raise PublicationError(
            "checked-out devel SHA differs from the exact preparation base SHA"
        )


def _version_from_commit(message: object, version_pattern: re.Pattern[str]) -> str:
    if not isinstance(message, str):
        raise PublicationError("upgrade branch commit has no message")
    match = re.fullmatch(r"build: coordinate Home Assistant (.+) test stack", message)
    if match is None or version_pattern.fullmatch(match.group(1)) is None:
        raise PublicationError("upgrade branch contains unexpected commit history")
    return match.group(1)


def _validate_unmanaged_requirements(
    parent_requirements: str, candidate_requirements: str, *, subject: str
) -> None:
    """Reject publisher changes outside the managed HA test stack block."""
    try:
        unchanged = unmanaged_requirements_text(parent_requirements) == (
            unmanaged_requirements_text(candidate_requirements)
        )
    except SyncError as err:
        raise PublicationError(
            f"{subject} has no valid managed HA requirements block: {err}"
        ) from err
    if not unchanged:
        raise PublicationError(
            f"{subject} contains changes outside the managed HA test stack"
        )


def validate_tested_requirements(
    source_sha: str, repository_root: Path, candidate_requirements: str
) -> None:
    """Compare local publisher output with unmanaged requirements at source HEAD."""
    result = run_git_process(
        ["show", f"{source_sha}:requirements_test.txt"],
        cwd=repository_root,
        check=True,
        text=True,
        timeout=10,
    )
    if not isinstance(result.stdout, str):
        raise PublicationError("Git returned non-text tested requirements")
    _validate_unmanaged_requirements(
        result.stdout, candidate_requirements, subject="requirements_test.txt"
    )


def _validate_support_transition(
    api: GitHubAPIProtocol,
    parent_entries: dict[str, dict[str, str]],
    branch_entries: dict[str, dict[str, str]],
    version: str,
    manifests: tuple[str, ...],
) -> set[str]:
    """Validate new-schema support files or a narrowly scoped legacy parent."""
    parent_support = {
        path: _blob_text(api, parent_entries[path]["sha"]) for path in SUPPORT_PATHS
    }
    branch_support = {
        path: _blob_text(api, branch_entries[path]["sha"]) for path in SUPPORT_PATHS
    }
    if not has_managed_support_schema(parent_support):
        # A pre-schema bot commit can be refreshed once, but it may only carry
        # the two files the previous publisher was allowed to change.
        allowed_changed = {"requirements_test.txt", CANDIDATE_REQUIREMENTS}
        legacy_support_paths = set(SUPPORT_PATHS) - {CANDIDATE_REQUIREMENTS}
        if any(
            branch_support[path] != parent_support[path]
            for path in legacy_support_paths
        ):
            raise PublicationError(
                "legacy automation commit changed support files before schema migration"
            )
        return allowed_changed

    try:
        expected_support = synchronize_support_texts(parent_support, version)
    except ValueError as err:
        raise PublicationError(
            f"automation parent has invalid managed support files: {err}"
        ) from err
    if branch_support != expected_support:
        raise PublicationError(
            "automation branch support files contain changes beyond the selected baseline"
        )
    return set(manifests)


def validate_branch_commit(
    api: GitHubAPIProtocol,
    branch_sha: str,
    source_sha: str,
    app_slug: str,
    manifests: tuple[str, ...],
    version_pattern: re.Pattern[str],
) -> tuple[dict[str, object], str, str]:
    """Require one verified App commit changing only managed baseline files."""
    response = _api_object(api, "GET", f"commits/{branch_sha}")
    assert response is not None
    commit = _object(response.get("commit"), "automation branch commit")
    if response.get("sha") != branch_sha:
        raise PublicationError(
            "automation branch commit SHA changed while inspecting it"
        )
    verification = _object(commit.get("verification"), "commit verification")
    if verification.get("verified") is not True:
        raise PublicationError("automation branch contains an unverified commit")
    author = _object(response.get("author"), "commit author")
    if author.get("login") != f"{app_slug}[bot]":
        raise PublicationError(
            "automation branch commit was not authored by the configured bot"
        )
    parents = _list(response.get("parents"), "commit parents")
    if len(parents) != 1:
        raise PublicationError("automation branch must contain one upgrade commit")
    parent_sha = _sha(_object(parents[0], "commit parent").get("sha"), "commit parent")
    version = _version_from_commit(commit.get("message"), version_pattern)
    branch_tree = _sha(
        _object(commit.get("tree"), "commit tree").get("sha"), "commit tree"
    )
    parent_commit = _api_object(api, "GET", f"git/commits/{parent_sha}")
    assert parent_commit is not None
    parent_tree = _sha(
        _object(parent_commit.get("tree"), "upgrade parent tree").get("sha"),
        "upgrade parent tree",
    )
    _, parent_entries = _tree(api, parent_tree)
    _, branch_entries = _tree(api, branch_tree)
    parent_leaves = _leaf_entries(parent_entries)
    branch_leaves = _leaf_entries(branch_entries)
    changed = {
        path
        for path in set(parent_leaves) | set(branch_leaves)
        if parent_leaves.get(path) != branch_leaves.get(path)
    }
    for label, entries in (
        ("upgrade parent", parent_entries),
        ("automation branch", branch_entries),
    ):
        for path in manifests:
            entry = entries.get(path)
            if (
                entry is None
                or entry.get("type") != "blob"
                or entry.get("mode") != "100644"
            ):
                raise PublicationError(f"{label} is missing a regular manifest {path}")
    allowed_changed = _validate_support_transition(
        api, parent_entries, branch_entries, version, manifests
    )
    if not changed or not changed.issubset(allowed_changed):
        raise PublicationError("automation branch commit changed unexpected files")
    parent_requirements = _blob_text(
        api, parent_entries["requirements_test.txt"]["sha"]
    )
    branch_requirements = _blob_text(
        api, branch_entries["requirements_test.txt"]["sha"]
    )
    _validate_unmanaged_requirements(
        parent_requirements,
        branch_requirements,
        subject="automation branch requirements",
    )
    active = _blob_text(api, branch_entries["requirements_test.txt"]["sha"])
    candidate = _blob_text(
        api, branch_entries["requirements/ha-candidate/requirements.txt"]["sha"]
    )
    if f"homeassistant=={version}" not in active.splitlines():
        raise PublicationError(
            "automation branch HA pin does not match its commit message"
        )
    if f"pytest-homeassistant[bluetooth]=={version}" not in active.splitlines():
        raise PublicationError(
            "automation branch fixture pin does not match its commit message"
        )
    candidates = [
        line.strip()
        for line in candidate.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if candidates != [f"homeassistant=={version}"]:
        raise PublicationError(
            "automation branch candidate pin does not match its commit message"
        )
    comparison = _api_object(api, "GET", f"compare/{parent_sha}...{source_sha}")
    assert comparison is not None
    if comparison.get("status") not in {"ahead", "identical"}:
        raise PublicationError(
            "automation branch parent is not an ancestor of the preparation source"
        )
    comparison = _api_object(api, "GET", f"compare/{parent_sha}...{branch_sha}")
    assert comparison is not None
    if comparison.get("total_commits") != 1:
        raise PublicationError("automation branch has unexpected commit history")
    files = _list(comparison.get("files"), "automation branch changed files")
    changed_paths = {_object(file, "changed file").get("filename") for file in files}
    if (
        not changed_paths
        or changed_paths != changed
        or not changed_paths.issubset(allowed_changed)
    ):
        raise PublicationError("automation branch history changes unexpected files")
    return commit, version, parent_sha


def validate_upgrade_pr(
    pr: dict[str, object],
    repository: str,
    branch_sha: str,
    app_slug: str,
    branch: str,
    base_branch: str,
) -> int:
    """Require the fixed same-repository bot branch and devel target."""
    head = _object(pr.get("head"), "PR head")
    base = _object(pr.get("base"), "PR base")
    head_repo = _object(head.get("repo"), "PR head repository")
    base_repo = _object(base.get("repo"), "PR base repository")
    creator = _object(pr.get("user"), "PR creator")
    if (
        head.get("ref") != branch
        or head_repo.get("full_name") != repository
        or base_repo.get("full_name") != repository
        or base.get("ref") != base_branch
        or creator.get("login") != f"{app_slug}[bot]"
        or head.get("sha") != branch_sha
    ):
        raise PublicationError(
            "open upgrade PR has an unexpected repository, bot, branch, or base"
        )
    number = pr.get("number")
    if not isinstance(number, int) or number <= 0:
        raise PublicationError("GitHub returned an invalid upgrade PR number")
    return number
