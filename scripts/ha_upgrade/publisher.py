"""Publish the validated HA upgrade through GitHub's verified commit API."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from pathlib import Path

from scripts.ha_upgrade.github import (
    GitHubAPI,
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
from scripts.ha_upgrade import remote
from scripts.ha_upgrade.advisories import upgrade_pr_body as _pr_body
from scripts.ha_upgrade.remote import (
    validate_upgrade_pr,
    require_published_branch_sha,
    wait_for_published_upgrade_pr,
)

from scripts.repository.ha_upgrade.support_baseline import (
    SUPPORT_PATHS,
    UPGRADE_PATHS,
    synchronize_support_texts,
)
from scripts.repository.ha_upgrade.version import HA_VERSION_PATTERN

UPGRADE_MANIFESTS = UPGRADE_PATHS
BRANCH = "automation/ha-stack-upgrade"
BASE_BRANCH = "devel"
VERSION_PATTERN = HA_VERSION_PATTERN


def _read_local_changes(version: str, source_sha: str) -> dict[str, bytes]:
    """Return changed manifest bytes and reject every other worktree change."""
    validate_version(version)
    root = Path.cwd()
    from scripts._shared.git import run_git_process

    changed = run_git_process(
        ["diff", "--no-renames", "--name-only", "-z", "HEAD"],
        cwd=root,
        check=True,
        text=False,
        timeout=10,
    )
    untracked = run_git_process(
        ["ls-files", "--others", "--exclude-standard", "-z"],
        cwd=root,
        check=True,
        text=False,
        timeout=10,
    )
    if not isinstance(changed.stdout, bytes) or not isinstance(untracked.stdout, bytes):
        raise PublicationError("Git returned an invalid changed-path list")
    paths = {
        item.decode("utf-8", errors="strict")
        for output in (changed.stdout, untracked.stdout)
        for item in output.split(b"\0")
        if item
    }
    unexpected = sorted(paths - set(UPGRADE_MANIFESTS))
    if unexpected:
        raise PublicationError(
            f"worktree changed files outside managed baseline: {unexpected}"
        )

    contents: dict[str, bytes] = {}
    for path in UPGRADE_MANIFESTS:
        file_path = root / path
        if file_path.is_symlink() or not file_path.is_file():
            raise PublicationError(f"upgrade manifest is missing or unsafe: {path}")
        contents[path] = file_path.read_bytes()
    active = contents["requirements_test.txt"].decode("utf-8")
    remote.validate_tested_requirements(source_sha, root, active)
    candidate = contents["requirements/ha-candidate/requirements.txt"].decode("utf-8")
    active_lines = [line.strip() for line in active.splitlines()]
    expected_active = {
        f"homeassistant=={version}",
        f"pytest-homeassistant[bluetooth]=={version}",
    }
    if not expected_active.issubset(active_lines):
        raise PublicationError(
            "validated requirements do not select the requested HA and fixture"
        )
    candidate_lines = [
        line.strip()
        for line in candidate.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if candidate_lines != [f"homeassistant=={version}"]:
        raise PublicationError(
            "candidate manifest does not match the requested HA version"
        )
    source_support: dict[str, str] = {}
    for path in SUPPORT_PATHS:
        result = run_git_process(
            ["show", f"{source_sha}:{path}"],
            cwd=root,
            check=True,
            text=True,
            timeout=10,
        )
        if not isinstance(result.stdout, str):
            raise PublicationError("Git returned a non-text support declaration")
        source_support[path] = result.stdout
    expected_support = synchronize_support_texts(source_support, version)
    support_texts = {path: contents[path].decode("utf-8") for path in SUPPORT_PATHS}
    if support_texts != expected_support:
        raise PublicationError(
            "managed support files contain changes beyond the selected preparation baseline: "
            + ", ".join(
                path
                for path in SUPPORT_PATHS
                if support_texts[path] != expected_support[path]
            )
        )
    return contents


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


def _pr_title(version: str) -> str:
    return f"build: coordinate Home Assistant {version} test stack"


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


def publish_upgrade(
    version: str,
    source_sha: str,
    repository: str,
    token: str,
    app_slug: str,
    *,
    api: GitHubAPIProtocol | None = None,
) -> str | None:
    """Create one verified commit and safely create/update its fixed bot PR."""
    validate_version(version)
    source_sha = _sha(source_sha, "preparation base")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise PublicationError("GITHUB_REPOSITORY must be owner/repository")
    if re.fullmatch(r"[a-z0-9-]+", app_slug) is None:
        raise PublicationError("GitHub App slug is invalid")
    if not token:
        raise PublicationError("a short-lived GitHub App token is required")
    api = api or GitHubAPI(repository, token)
    remote.require_preparation_checkout(source_sha)
    contents = _read_local_changes(version, source_sha)
    changed_paths = _changed_manifest_paths(contents)
    owner = repository.split("/", 1)[0]
    state = _load_remote_state(api, owner, source_sha, repository, app_slug)
    if not changed_paths:
        return None
    body = _pr_body(version, api, repository=repository, source_sha=source_sha)
    tree_sha, _ = _new_tree(
        api, state.base_tree_sha, state.base_entries, contents, changed_paths
    )
    if remote.existing_upgrade_tree_matches(
        state.prior_commit,
        state.prior_version,
        state.prior_parent_sha,
        version,
        tree_sha,
        source_sha,
    ):
        if state.existing_pr is not None:
            return _ensure_pr_metadata(
                api, state, owner, source_sha, repository, app_slug, version, body
            )
        assert state.branch_sha is not None
        _recheck_publication_state(
            api, owner, source_sha, state.branch_sha, None, repository, app_slug
        )
        return _create_pr(
            api,
            version=version,
            branch_sha=state.branch_sha,
            repository=repository,
            app_slug=app_slug,
            body=body,
        )

    commit_sha = _create_verified_commit(api, tree_sha, source_sha, version)
    return _publish_commit_ref_and_pr(
        api, state, owner, source_sha, repository, app_slug, version, commit_sha, body
    )


def _load_remote_state(
    api: GitHubAPIProtocol,
    owner: str,
    source_sha: str,
    repository: str,
    app_slug: str,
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
    branch_ref = _api_object(api, "GET", f"git/ref/heads/{BRANCH}", missing_ok=True)
    branch_sha: str | None = None
    if branch_ref is not None:
        branch_object = _object(branch_ref.get("object"), "automation branch ref")
        branch_sha = _sha(branch_object.get("sha"), "automation branch ref")
    existing_pr = (
        remote.read_current_upgrade_pr(
            api, owner, repository, branch_sha, app_slug, BRANCH, BASE_BRANCH
        )
        if branch_sha is not None
        else None
    )
    if branch_sha is None and _pull_request(api, owner, BRANCH):
        raise PublicationError("an open upgrade PR has no automation branch")
    existing_number: int | None = None
    prior_commit: dict[str, object] | None = None
    prior_version: str | None = None
    prior_parent_sha: str | None = None
    if branch_sha is not None:
        if existing_pr is not None:
            existing_number = remote.validate_upgrade_pr(
                existing_pr, repository, branch_sha, app_slug, BRANCH, BASE_BRANCH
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
        )
        require_published_branch_sha(api, BRANCH, state.branch_sha)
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
        updated, repository, state.branch_sha, app_slug, BRANCH, BASE_BRANCH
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
) -> str:
    _recheck_publication_state(
        api,
        owner,
        source_sha,
        state.branch_sha,
        state.existing_number,
        repository,
        app_slug,
    )
    if state.branch_sha is None:
        api.request(
            "POST", "git/refs", {"ref": f"refs/heads/{BRANCH}", "sha": commit_sha}
        )
    else:
        api.request(
            "PATCH",
            f"git/refs/heads/{BRANCH}",
            {"sha": commit_sha, "force": True},
        )
    published_ref = _api_object(api, "GET", f"git/ref/heads/{BRANCH}")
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
        )
    try:
        wait_for_published_upgrade_pr(
            api,
            owner,
            repository,
            commit_sha,
            app_slug,
            BRANCH,
            BASE_BRANCH,
            expected_number=state.existing_number,
        )
        require_published_branch_sha(api, BRANCH, commit_sha)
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
    validate_upgrade_pr(updated, repository, commit_sha, app_slug, BRANCH, BASE_BRANCH)
    return _pr_url(updated)


def _changed_manifest_paths(contents: dict[str, bytes]) -> set[str]:
    from scripts._shared.git import run_git_process

    changed: set[str] = set()
    for path, raw in contents.items():
        original = run_git_process(
            ["show", f"HEAD:{path}"],
            cwd=Path.cwd(),
            check=True,
            text=False,
            timeout=5,
        )
        if not isinstance(original.stdout, bytes):
            raise PublicationError(f"Git returned invalid content for {path}")
        if original.stdout != raw:
            changed.add(path)
    return changed


def _recheck_publication_state(
    api: GitHubAPIProtocol,
    owner: str,
    source_sha: str,
    old_branch_sha: str | None,
    existing_number: int | None,
    repository: str,
    app_slug: str,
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
    branch_ref = _api_object(api, "GET", f"git/ref/heads/{BRANCH}", missing_ok=True)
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
    prs = _pull_request(api, owner, BRANCH)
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
            BRANCH,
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
) -> str:
    return remote.create_upgrade_pr(
        api,
        _pr_title(version),
        body,
        repository,
        branch_sha,
        app_slug,
        BRANCH,
        BASE_BRANCH,
    )


def validate_version(value: str) -> None:
    """Accept only explicit three-component package versions."""
    if VERSION_PATTERN.fullmatch(value) is None:
        raise PublicationError("HA_VERSION must be a plain three-part package version")
