"""Publish verified commits, refs, and pull requests through GitHub's API."""

from __future__ import annotations

import base64
from dataclasses import dataclass

from scripts.ha_upgrade import remote
from scripts.ha_upgrade.github import (
    GitHubAPIProtocol,
    PublicationError,
    _api_object,
    _leaf_entries,
    _list,
    _object,
    _pr_url,
    _pull_request,
    _sha,
    _tree,
)
from scripts.ha_upgrade.remote import (
    require_published_branch_sha,
    validate_upgrade_pr,
    wait_for_published_upgrade_pr,
)
from scripts.ha_upgrade.publisher_support import (
    BASE_BRANCH,
    BRANCH,
    UPGRADE_MANIFESTS,
    VERSION_PATTERN,
)


@dataclass(frozen=True)
class RemoteState:
    """Validated remote base, automation ref, and associated PR state."""

    base_tree_sha: str
    base_entries: dict[str, dict[str, str]]
    branch_sha: str | None
    existing_pr: dict[str, object] | None
    existing_number: int | None
    prior_commit: dict[str, object] | None
    prior_version: str | None
    prior_parent_sha: str | None
    branch_name: str


def _pr_title(version: str) -> str:
    return f"build: coordinate Home Assistant {version} test stack"


def _new_tree(
    api: GitHubAPIProtocol,
    base_tree_sha: str,
    base_entries: dict[str, dict[str, str]],
    contents: dict[str, bytes],
    changed_paths: set[str],
) -> tuple[str, dict[str, dict[str, str]]]:
    blobs: dict[str, str] = {}
    for path in sorted(changed_paths):
        blob = _api_object(
            api,
            "POST",
            "git/blobs",
            {
                "content": base64.b64encode(contents[path]).decode("ascii"),
                "encoding": "base64",
            },
        )
        assert blob is not None
        blobs[path] = _sha(blob.get("sha"), "blob")
    entries = [
        {"path": path, "mode": "100644", "type": "blob", "sha": blobs[path]}
        for path in sorted(changed_paths)
    ]
    tree = _api_object(
        api, "POST", "git/trees", {"base_tree": base_tree_sha, "tree": entries}
    )
    assert tree is not None
    tree_sha = _sha(tree.get("sha"), "tree")
    _, actual_entries = _tree(api, tree_sha)
    expected_entries = {path: dict(entry) for path, entry in base_entries.items()}
    for path, blob_sha in blobs.items():
        expected_entries[path] = {"mode": "100644", "type": "blob", "sha": blob_sha}
    if _leaf_entries(actual_entries) != _leaf_entries(expected_entries):
        raise PublicationError(
            "GitHub created a tree that differs from the validated manifests"
        )
    return tree_sha, actual_entries


def _load_remote_state(
    api: GitHubAPIProtocol,
    owner: str,
    source_sha: str,
    repository: str,
    app_slug: str,
    *,
    branch: str = BRANCH,
) -> RemoteState:
    base_ref = _api_object(api, "GET", f"git/ref/heads/{BASE_BRANCH}")
    assert base_ref is not None
    base_object = _object(base_ref.get("object"), "devel ref")
    if _sha(base_object.get("sha"), "devel ref") != source_sha:
        raise PublicationError("devel moved after preparation; rerun the workflow")
    base_commit = _api_object(api, "GET", f"git/commits/{source_sha}")
    assert base_commit is not None
    base_tree_sha = _sha(
        _object(base_commit.get("tree"), "devel tree").get("sha"), "devel tree"
    )
    actual_base_tree_sha, base_entries = _tree(api, base_tree_sha)
    if actual_base_tree_sha != base_tree_sha:
        raise PublicationError("GitHub returned a mismatched devel tree")
    for path in UPGRADE_MANIFESTS:
        entry = base_entries.get(path)
        if (
            entry is None
            or entry.get("type") != "blob"
            or entry.get("mode") != "100644"
        ):
            raise PublicationError(
                f"devel does not contain a regular manifest at {path}"
            )
    branch_ref = _api_object(api, "GET", f"git/ref/heads/{branch}", missing_ok=True)
    branch_sha: str | None = None
    if branch_ref is not None:
        branch_object = _object(branch_ref.get("object"), "automation branch ref")
        branch_sha = _sha(branch_object.get("sha"), "automation branch ref")
    existing_pr = (
        remote.read_current_upgrade_pr(
            api, owner, repository, branch_sha, app_slug, branch, BASE_BRANCH
        )
        if branch_sha is not None
        else None
    )
    if branch_sha is None and _pull_request(api, owner, branch):
        raise PublicationError("an open upgrade PR has no automation branch")
    existing_number: int | None = None
    prior_commit: dict[str, object] | None = None
    prior_version: str | None = None
    prior_parent_sha: str | None = None
    if branch_sha is not None:
        if existing_pr is not None:
            existing_number = remote.validate_upgrade_pr(
                existing_pr, repository, branch_sha, app_slug, branch, BASE_BRANCH
            )
        try:
            prior_commit, prior_version, prior_parent_sha = (
                remote.validate_branch_commit(
                    api,
                    branch_sha,
                    source_sha,
                    app_slug,
                    UPGRADE_MANIFESTS,
                    VERSION_PATTERN,
                )
            )
        except PublicationError as err:
            if existing_pr is None:
                raise
            raise remote.preserved_existing_pr_error(err, existing_pr) from err
    return RemoteState(
        base_tree_sha,
        base_entries,
        branch_sha,
        existing_pr,
        existing_number,
        prior_commit,
        prior_version,
        prior_parent_sha,
        branch,
    )


def _ensure_pr_metadata(
    api: GitHubAPIProtocol,
    state: RemoteState,
    owner: str,
    source_sha: str,
    repository: str,
    app_slug: str,
    version: str,
    body: str,
) -> str:
    """Repair stale PR title/body on a retry without redundant metadata writes."""
    assert state.existing_pr is not None
    assert state.existing_number is not None
    assert state.branch_sha is not None
    title = _pr_title(version)
    if (
        state.existing_pr.get("title") == title
        and state.existing_pr.get("body") == body
    ):
        return _pr_url(state.existing_pr)
    try:
        _recheck_publication_state(
            api,
            owner,
            source_sha,
            state.branch_sha,
            state.existing_number,
            repository,
            app_slug,
            branch=state.branch_name,
        )
        require_published_branch_sha(api, state.branch_name, state.branch_sha)
    except PublicationError as err:
        raise PublicationError(
            f"existing upgrade PR #{state.existing_number} metadata was not "
            f"edited by this attempt: {err}"
        ) from err
    updated = _api_object(
        api,
        "PATCH",
        f"pulls/{state.existing_number}",
        {"title": title, "body": body},
    )
    assert updated is not None
    validate_upgrade_pr(
        updated, repository, state.branch_sha, app_slug, state.branch_name, BASE_BRANCH
    )
    return _pr_url(updated)


def _create_verified_commit(
    api: GitHubAPIProtocol,
    tree_sha: str,
    source_sha: str,
    version: str,
) -> str:
    commit = _api_object(
        api,
        "POST",
        "git/commits",
        {"message": _pr_title(version), "tree": tree_sha, "parents": [source_sha]},
    )
    assert commit is not None
    commit_sha = _sha(commit.get("sha"), "new commit")
    if (
        _sha(
            _object(commit.get("tree"), "new commit tree").get("sha"), "new commit tree"
        )
        != tree_sha
    ):
        raise PublicationError("GitHub created a commit with the wrong tree")
    parents = _list(commit.get("parents"), "new commit parents")
    if (
        len(parents) != 1
        or _sha(
            _object(parents[0], "new commit parent").get("sha"), "new commit parent"
        )
        != source_sha
    ):
        raise PublicationError(
            "GitHub created a commit with the wrong preparation base parent"
        )
    verification = _object(commit.get("verification"), "new commit verification")
    if verification.get("verified") is not True:
        raise PublicationError(
            "GitHub did not verify the App-created commit; branch was not changed"
        )
    return commit_sha


def _publish_commit_ref_and_pr(
    api: GitHubAPIProtocol,
    state: RemoteState,
    owner: str,
    source_sha: str,
    repository: str,
    app_slug: str,
    version: str,
    commit_sha: str,
    body: str,
    *,
    branch: str = BRANCH,
) -> str:
    _recheck_publication_state(
        api,
        owner,
        source_sha,
        state.branch_sha,
        state.existing_number,
        repository,
        app_slug,
        branch=branch,
    )
    if state.branch_sha is None:
        api.request(
            "POST", "git/refs", {"ref": f"refs/heads/{branch}", "sha": commit_sha}
        )
    else:
        api.request(
            "PATCH",
            f"git/refs/heads/{branch}",
            {"sha": commit_sha, "force": True},
        )
    published_ref = _api_object(api, "GET", f"git/ref/heads/{branch}")
    assert published_ref is not None
    if (
        _sha(
            _object(published_ref.get("object"), "published branch ref").get("sha"),
            "published branch ref",
        )
        != commit_sha
    ):
        raise PublicationError(
            "automation branch changed during publication; PR was not modified"
        )
    if state.existing_number is None:
        return _create_pr(
            api,
            version=version,
            branch_sha=commit_sha,
            repository=repository,
            app_slug=app_slug,
            body=body,
            branch=branch,
        )
    try:
        wait_for_published_upgrade_pr(
            api,
            owner,
            repository,
            commit_sha,
            app_slug,
            branch,
            BASE_BRANCH,
            expected_number=state.existing_number,
        )
        require_published_branch_sha(api, branch, commit_sha)
    except PublicationError as err:
        raise PublicationError(
            f"existing upgrade PR #{state.existing_number} metadata was not "
            f"edited by this attempt after branch publication: {err}"
        ) from err
    updated = _api_object(
        api,
        "PATCH",
        f"pulls/{state.existing_number}",
        {
            "title": _pr_title(version),
            "body": body,
        },
    )
    assert updated is not None
    validate_upgrade_pr(updated, repository, commit_sha, app_slug, branch, BASE_BRANCH)
    return _pr_url(updated)


def _recheck_publication_state(
    api: GitHubAPIProtocol,
    owner: str,
    source_sha: str,
    old_branch_sha: str | None,
    existing_number: int | None,
    repository: str,
    app_slug: str,
    *,
    branch: str = BRANCH,
) -> None:
    base_ref = _api_object(api, "GET", f"git/ref/heads/{BASE_BRANCH}")
    assert base_ref is not None
    if (
        _sha(_object(base_ref.get("object"), "devel ref").get("sha"), "devel ref")
        != source_sha
    ):
        raise PublicationError(
            "devel moved during publication; no branch ref was changed"
        )
    branch_ref = _api_object(api, "GET", f"git/ref/heads/{branch}", missing_ok=True)
    current_sha = None
    if branch_ref is not None:
        current_sha = _sha(
            _object(branch_ref.get("object"), "automation branch ref").get("sha"),
            "automation branch ref",
        )
    if current_sha != old_branch_sha:
        raise PublicationError(
            "automation branch changed concurrently; refusing to overwrite it"
        )
    prs = _pull_request(api, owner, branch)
    if existing_number is None:
        if prs:
            raise PublicationError(
                "an upgrade PR appeared concurrently; refusing to publish"
            )
    elif (
        len(prs) != 1
        or validate_upgrade_pr(
            prs[0],
            repository,
            old_branch_sha or "",
            app_slug,
            branch,
            BASE_BRANCH,
        )
        != existing_number
    ):
        raise PublicationError("upgrade PR changed concurrently; refusing to publish")


def _create_pr(
    api: GitHubAPIProtocol,
    version: str,
    *,
    branch_sha: str,
    repository: str,
    app_slug: str,
    body: str,
    branch: str = BRANCH,
) -> str:
    return remote.create_upgrade_pr(
        api,
        _pr_title(version),
        body,
        repository,
        branch_sha,
        app_slug,
        branch,
        BASE_BRANCH,
    )
