"""Validate the existing automation commit and pull request before updates."""

from __future__ import annotations

import re
import time
from pathlib import Path

from scripts.ha_upgrade.github import (
    GitHubAPIProtocol,
    PublicationError,
    _api_object,
    _blob_text,
    _leaf_entries,
    _list,
    _object,
    _pull_request,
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

PR_HEAD_READ_TIMEOUT_SECONDS = 5.0
PR_HEAD_READ_INTERVAL_SECONDS = 0.5


def _monotonic() -> float:
    return time.monotonic()


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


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
    number = validate_upgrade_pr_identity(pr, repository, app_slug, branch, base_branch)
    head = _object(pr.get("head"), "PR head")
    actual_sha = head.get("sha")
    if actual_sha != branch_sha:
        raise PublicationError(
            f"upgrade PR head SHA mismatch: expected {branch_sha}, observed {actual_sha}"
        )
    return number


def validate_upgrade_pr_identity(
    pr: dict[str, object],
    repository: str,
    app_slug: str,
    branch: str,
    base_branch: str,
) -> int:
    """Validate immutable PR identity and target independently of head freshness."""
    head = _object(pr.get("head"), "PR head")
    base = _object(pr.get("base"), "PR base")
    head_repo = _object(head.get("repo"), "PR head repository")
    base_repo = _object(base.get("repo"), "PR base repository")
    creator = _object(pr.get("user"), "PR creator")
    identity = (
        ("head branch", head.get("ref"), branch),
        ("head repository", head_repo.get("full_name"), repository),
        ("base repository", base_repo.get("full_name"), repository),
        ("base branch", base.get("ref"), base_branch),
        ("PR creator", creator.get("login"), f"{app_slug}[bot]"),
    )
    for label, observed, expected in identity:
        if observed != expected:
            raise PublicationError(
                f"upgrade PR {label} mismatch: expected {expected}, observed {observed}"
            )
    number = pr.get("number")
    if not isinstance(number, int) or number <= 0:
        raise PublicationError("GitHub returned an invalid upgrade PR number")
    return number


def wait_for_published_upgrade_pr(
    api: GitHubAPIProtocol,
    owner: str,
    repository: str,
    branch_sha: str,
    app_slug: str,
    branch: str,
    base_branch: str,
    *,
    expected_number: int | None = None,
) -> dict[str, object]:
    """Read until the PR view catches up with the branch ref just published."""
    deadline = _monotonic() + PR_HEAD_READ_TIMEOUT_SECONDS
    observed_sha = "missing"
    while True:
        prs = _pull_request(api, owner, branch)
        if len(prs) > 1:
            raise PublicationError(
                f"multiple open PRs use the automation branch for expected PR #{expected_number}"
                if expected_number is not None
                else "multiple open PRs use the automation branch"
            )
        if prs:
            pr = prs[0]
            number = validate_upgrade_pr_identity(
                pr, repository, app_slug, branch, base_branch
            )
            if expected_number is not None and number != expected_number:
                raise PublicationError(
                    f"upgrade PR number changed during publication: expected {expected_number}, observed {number}"
                )
            head = _object(pr.get("head"), "PR head")
            observed_sha = str(head.get("sha", "missing"))
            if observed_sha == branch_sha:
                return pr
            ref = _api_object(api, "GET", f"git/ref/heads/{branch}")
            assert ref is not None
            current_sha = _sha(
                _object(ref.get("object"), "automation branch ref").get("sha"),
                "automation branch ref",
            )
            if current_sha != branch_sha:
                raise PublicationError(
                    f"automation branch changed during PR #{expected_number or 'creation'} reconciliation: "
                    f"expected {branch_sha}, observed {current_sha}"
                )
        else:
            # A temporarily empty list can be another stale read model. Keep
            # reconciling only while the published branch still has our SHA.
            ref = _api_object(api, "GET", f"git/ref/heads/{branch}")
            assert ref is not None
            current_sha = _sha(
                _object(ref.get("object"), "automation branch ref").get("sha"),
                "automation branch ref",
            )
            if current_sha != branch_sha:
                raise PublicationError(
                    f"automation branch changed while reconciling PR #{expected_number or 'creation'}: "
                    f"expected {branch_sha}, observed {current_sha}"
                )
        remaining = deadline - _monotonic()
        if remaining <= 0:
            raise PublicationError(
                f"upgrade PR #{expected_number or 'creation'} head did not converge after branch publication: "
                f"expected {branch_sha}, observed {observed_sha} after "
                f"{PR_HEAD_READ_TIMEOUT_SECONDS:g}s polling budget"
            )
        _sleep(min(PR_HEAD_READ_INTERVAL_SECONDS, remaining))


def read_current_upgrade_pr(
    api: GitHubAPIProtocol,
    owner: str,
    repository: str,
    branch_sha: str,
    app_slug: str,
    branch: str,
    base_branch: str,
) -> dict[str, object] | None:
    """Recover a prior partial publication when only the PR head view lagged."""
    prs = _pull_request(api, owner, branch)
    if len(prs) > 1:
        raise PublicationError("multiple open PRs use the automation branch")
    if not prs:
        return None
    try:
        number = validate_upgrade_pr_identity(
            prs[0], repository, app_slug, branch, base_branch
        )
        return wait_for_published_upgrade_pr(
            api,
            owner,
            repository,
            branch_sha,
            app_slug,
            branch,
            base_branch,
            expected_number=number,
        )
    except PublicationError as err:
        raise preserved_existing_pr_error(err, prs[0]) from err


def require_published_branch_sha(
    api: GitHubAPIProtocol,
    branch: str,
    expected_sha: str,
    *,
    stage: str = "PR metadata PATCH",
) -> None:
    """Require the expected branch SHA immediately before the requested stage."""
    ref = _api_object(api, "GET", f"git/ref/heads/{branch}")
    assert ref is not None
    observed = _sha(
        _object(ref.get("object"), "published branch ref").get("sha"),
        "published branch ref",
    )
    if observed != expected_sha:
        raise PublicationError(
            f"automation branch SHA mismatch before {stage}: "
            f"expected {expected_sha}, observed {observed}"
        )


def verify_created_upgrade_pr(
    api: GitHubAPIProtocol,
    response: dict[str, object],
    repository: str,
    branch_sha: str,
    app_slug: str,
    branch: str,
    base_branch: str,
) -> str:
    """Verify a PR after POST, reporting that its submitted metadata may exist."""
    number = response.get("number")
    pr_context = (
        f"upgrade PR #{number} was created"
        if isinstance(number, int) and number > 0
        else "the PR creation POST succeeded and a PR may exist"
    )
    try:
        number = validate_upgrade_pr_identity(
            response, repository, app_slug, branch, base_branch
        )
        published = wait_for_published_upgrade_pr(
            api,
            repository.split("/", 1)[0],
            repository,
            branch_sha,
            app_slug,
            branch,
            base_branch,
            expected_number=number,
        )
        require_published_branch_sha(
            api, branch, branch_sha, stage="post-creation verification"
        )
        published_url = _pr_url(published)
    except PublicationError as err:
        raise PublicationError(
            f"{pr_context}, but post-creation verification failed for expected "
            f"branch SHA {branch_sha}: {err}; submitted PR metadata may remain, "
            "and no rollback was attempted"
        ) from err
    return published_url


def create_upgrade_pr(
    api: GitHubAPIProtocol,
    title: str,
    body: str,
    repository: str,
    branch_sha: str,
    app_slug: str,
    branch: str,
    base_branch: str,
) -> str:
    """Guard, create, and verify a PR with stage-aware partial-create errors."""
    try:
        require_published_branch_sha(api, branch, branch_sha, stage="PR creation POST")
    except PublicationError as err:
        raise PublicationError(
            f"refusing PR creation POST; no PR was created by this attempt: {err}"
        ) from err
    try:
        response = _api_object(
            api,
            "POST",
            "pulls",
            {"title": title, "head": branch, "base": base_branch, "body": body},
        )
    except PublicationError as err:
        raise PublicationError(
            f"PR creation POST outcome is uncertain for expected branch SHA "
            f"{branch_sha}; a PR may already exist: {err}; no rollback was attempted"
        ) from err
    assert response is not None
    return verify_created_upgrade_pr(
        api, response, repository, branch_sha, app_slug, branch, base_branch
    )
