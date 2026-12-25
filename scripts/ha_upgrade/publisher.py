"""Publish the validated HA upgrade through GitHub's verified commit API."""

from __future__ import annotations

import re
from pathlib import Path

from scripts.ha_upgrade.github import (
    GitHubAPI,
    GitHubAPIProtocol,
    PublicationError,
    _blob_text,
    _sha,
)
from scripts.ha_upgrade import remote
from scripts.ha_upgrade.advisories import upgrade_pr_body as _pr_body
from scripts.ha_upgrade.supersession import (
    _reject_ambiguous_proposals,
    _validate_superseded_pr,
    version_branch,
)
from scripts.ha_upgrade.publication import (
    _pr_title as _publication_pr_title,
    _create_pr,
    _create_verified_commit,
    _ensure_pr_metadata,
    _load_remote_state,
    _new_tree,
    _publish_commit_ref_and_pr,
    _recheck_publication_state,
)
from scripts.repository.ha_upgrade.support_baseline import (
    SUPPORT_PATHS,
    synchronize_support_texts,
)
from scripts.repository.ha_upgrade.version import (
    selected_stack_version,
)
from scripts.ha_upgrade.publisher_support import (
    BRANCH,
    UPGRADE_MANIFESTS,
    VERSION_PATTERN,
)


def _pr_title(version: str) -> str:
    """Return the title used for a coordinated upgrade proposal."""
    return _publication_pr_title(version)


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


def publish_upgrade(
    version: str,
    source_sha: str,
    repository: str,
    token: str,
    app_slug: str,
    *,
    supersedes_pr: int | None = None,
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
    if supersedes_pr is not None and (
        isinstance(supersedes_pr, bool)
        or not isinstance(supersedes_pr, int)
        or supersedes_pr <= 0
    ):
        raise PublicationError("supersedes-pr must be a positive ASCII PR number")
    api = api or GitHubAPI(repository, token)
    remote.require_preparation_checkout(source_sha)
    contents = _read_local_changes(version, source_sha)
    changed_paths = _changed_manifest_paths(contents)
    owner = repository.split("/", 1)[0]
    if supersedes_pr is not None:
        prior_number, prior_head_sha, prior_version = _validate_superseded_pr(
            api,
            supersedes_pr,
            version,
            source_sha,
            repository,
            app_slug,
        )
        branch = version_branch(version)
        state = _load_remote_state(
            api, owner, source_sha, repository, app_slug, branch=branch
        )
        if state.branch_sha is not None and state.prior_version != version:
            raise PublicationError(
                f"occupied version ref {branch} contains a different HA proposal"
            )
        prior_version_floor = prior_version
    else:
        prior_number = None
        prior_head_sha = None
        branch = BRANCH
        state = _load_remote_state(api, owner, source_sha, repository, app_slug)
        prior_version_floor = None

    baseline = selected_stack_version(
        _blob_text(api, state.base_entries["requirements_test.txt"]["sha"]),
        source="devel",
    )
    selected = selected_stack_version(
        contents["requirements_test.txt"].decode("utf-8"), source="generated"
    )
    if selected < baseline:
        raise PublicationError("selected HA version must not be older than devel")
    if prior_version_floor is not None:
        if selected <= prior_version_floor:
            raise PublicationError(
                "selected HA version must be newer than superseded PR"
            )
    if selected == baseline:
        return None
    _reject_ambiguous_proposals(
        api,
        repository,
        app_slug,
        target_branch=branch,
        superseded_number=prior_number,
    )
    if not changed_paths:
        return None
    body = _pr_body(
        version,
        api,
        repository=repository,
        source_sha=source_sha,
        superseded_pr=prior_number,
        superseded_head_sha=prior_head_sha,
    )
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
            api,
            owner,
            source_sha,
            state.branch_sha,
            None,
            repository,
            app_slug,
            branch=branch,
        )
        return _create_pr(
            api,
            version=version,
            branch_sha=state.branch_sha,
            repository=repository,
            app_slug=app_slug,
            body=body,
            branch=branch,
        )

    commit_sha = _create_verified_commit(api, tree_sha, source_sha, version)
    return _publish_commit_ref_and_pr(
        api,
        state,
        owner,
        source_sha,
        repository,
        app_slug,
        version,
        commit_sha,
        body,
        branch=branch,
    )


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


def validate_version(value: str) -> None:
    """Accept only explicit three-component package versions."""
    if VERSION_PATTERN.fullmatch(value) is None:
        raise PublicationError("HA_VERSION must be a plain three-part package version")
