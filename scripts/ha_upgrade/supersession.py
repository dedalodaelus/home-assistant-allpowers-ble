"""Validate explicitly superseded coordinated upgrade proposals."""

from __future__ import annotations

import re

from scripts.ha_upgrade import remote
from scripts.ha_upgrade.github import (
    GitHubAPIProtocol,
    PublicationError,
    _api_object,
    _blob_text,
    _list,
    _object,
    _sha,
    _tree,
)
from scripts.repository.ha_upgrade.version import (
    HA_VERSION_PATTERN,
    HAVersion,
    selected_stack_version,
)

BRANCH = "automation/ha-stack-upgrade"
BASE_BRANCH = "devel"


def _pr_title(version: str) -> str:
    return f"build: coordinate Home Assistant {version} test stack"


def version_branch(version: str) -> str:
    """Return the deterministic ref for an explicitly superseding proposal."""
    if HA_VERSION_PATTERN.fullmatch(version) is None:
        raise PublicationError("HA_VERSION must be a plain three-part package version")
    return f"automation/ha-stack-upgrades/{version}"


def _tree_for_commit(
    api: GitHubAPIProtocol, commit_sha: str
) -> dict[str, dict[str, str]]:
    commit = _api_object(api, "GET", f"git/commits/{commit_sha}")
    assert commit is not None
    if commit.get("sha") != commit_sha:
        raise PublicationError("proposal head changed while inspecting its commit")
    tree = _object(commit.get("tree"), "proposal commit tree")
    _, entries = _tree(api, _sha(tree.get("sha"), "proposal commit tree"))
    return entries


def _validate_superseded_pr(
    api: GitHubAPIProtocol,
    number: int,
    selected_version: str,
    source_sha: str,
    repository: str,
    app_slug: str,
) -> tuple[int, str, HAVersion]:
    """Validate the old proposal's current identity and effective HA stack."""
    pr = _api_object(api, "GET", f"pulls/{number}")
    assert pr is not None
    if pr.get("state") != "open" or pr.get("merged") is True:
        raise PublicationError(f"superseded PR #{number} must be open and unmerged")
    head = _object(pr.get("head"), "superseded PR head")
    branch = head.get("ref")
    if not isinstance(branch, str) or not (
        branch == BRANCH
        or re.fullmatch(r"automation/ha-stack-upgrades/[0-9]+\.[0-9]+\.[0-9]+", branch)
    ):
        raise PublicationError(f"PR #{number} does not use a recognized upgrade ref")
    remote.validate_upgrade_pr_identity(pr, repository, app_slug, branch, BASE_BRANCH)
    head_sha = _sha(head.get("sha"), "superseded PR head")
    branch_ref = _api_object(api, "GET", f"git/ref/heads/{branch}")
    assert branch_ref is not None
    current_sha = _sha(
        _object(branch_ref.get("object"), "superseded ref").get("sha"),
        "superseded ref",
    )
    if current_sha != head_sha:
        raise PublicationError(f"PR #{number} head and upgrade ref do not match")
    entries = _tree_for_commit(api, head_sha)
    for path in (
        "requirements_test.txt",
        "requirements/ha-candidate/requirements.txt",
    ):
        entry = entries.get(path)
        if (
            entry is None
            or entry.get("type") != "blob"
            or entry.get("mode") != "100644"
        ):
            raise PublicationError(f"PR #{number} lacks a regular {path}")
    requirements = _blob_text(api, entries["requirements_test.txt"]["sha"])
    candidate = _blob_text(
        api, entries["requirements/ha-candidate/requirements.txt"]["sha"]
    )
    try:
        effective = selected_stack_version(requirements, source=f"PR #{number}")
    except ValueError as error:
        raise PublicationError(str(error)) from error
    candidate_lines = [
        line.strip()
        for line in candidate.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    expected_candidate = (
        f"homeassistant=={effective.major}.{effective.minor}.{effective.patch}"
    )
    if candidate_lines != [expected_candidate]:
        raise PublicationError(f"PR #{number} candidate and active HA pins differ")
    _validate_originating_commit(api, number, effective, app_slug, source_sha)
    if (
        branch != BRANCH
        and branch.removeprefix("automation/ha-stack-upgrades/")
        != expected_candidate.partition("==")[2]
    ):
        raise PublicationError(
            f"PR #{number} versioned ref does not match its selected HA version"
        )
    if effective >= HAVersion.parse(selected_version):
        raise PublicationError(
            f"selected HA version must be newer than superseded PR #{number}"
        )
    latest = _api_object(api, "GET", f"pulls/{number}")
    assert latest is not None
    latest_head = _object(latest.get("head"), "current superseded PR head")
    if (
        latest.get("number") != number
        or latest.get("state") != "open"
        or latest_head.get("sha") != head_sha
        or latest_head.get("ref") != branch
    ):
        raise PublicationError(f"PR #{number} changed while it was being validated")
    remote.validate_upgrade_pr_identity(
        latest, repository, app_slug, branch, BASE_BRANCH
    )
    final_ref = _api_object(api, "GET", f"git/ref/heads/{branch}")
    assert final_ref is not None
    final_sha = _sha(
        _object(final_ref.get("object"), "current superseded ref").get("sha"),
        "current superseded ref",
    )
    if final_sha != head_sha:
        raise PublicationError(f"PR #{number} ref changed while it was being validated")
    return number, head_sha, effective


def _validate_originating_commit(
    api: GitHubAPIProtocol,
    number: int,
    selected: HAVersion,
    app_slug: str,
    source_sha: str,
) -> None:
    """Require a verified App commit whose tree selected the effective PR pins."""
    commits = _list(
        api.request("GET", f"pulls/{number}/commits?per_page=100&page=1"),
        "superseded upgrade commits",
    )
    if not commits or len(commits) >= 100:
        raise PublicationError(
            f"PR #{number} has no bounded, verifiable upgrade history"
        )
    expected = f"{selected.major}.{selected.minor}.{selected.patch}"
    verified_matches = 0
    for raw in commits:
        item = _object(raw, "superseded PR commit")
        sha = _sha(item.get("sha"), "superseded PR commit")
        author_value = item.get("author")
        author = author_value if isinstance(author_value, dict) else {}
        if author.get("login") != f"{app_slug}[bot]":
            continue
        details = _object(item.get("commit"), "superseded App commit")
        verification = _object(
            details.get("verification"), "superseded App verification"
        )
        if verification.get("verified") is not True:
            raise PublicationError(f"PR #{number} contains an unverified App commit")
        if details.get("message") != _pr_title(expected):
            continue
        entries = _tree_for_commit(api, sha)
        requirements_entry = entries.get("requirements_test.txt")
        candidate_entry = entries.get("requirements/ha-candidate/requirements.txt")
        if requirements_entry is None or candidate_entry is None:
            continue
        try:
            commit_version = selected_stack_version(
                _blob_text(api, requirements_entry["sha"]), source="verified App commit"
            )
        except ValueError as error:
            raise PublicationError(str(error)) from error
        candidate = _blob_text(api, candidate_entry["sha"])
        candidate_pins = [
            line.strip()
            for line in candidate.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        if commit_version == selected and candidate_pins == [
            f"homeassistant=={expected}"
        ]:
            parents = _list(item.get("parents"), "verified App commit parents")
            if len(parents) != 1:
                raise PublicationError(
                    f"PR #{number} verified App commit has unexpected history"
                )
            parent_sha = _sha(
                _object(parents[0], "verified App commit parent").get("sha"),
                "verified App commit parent",
            )
            comparison = _api_object(api, "GET", f"compare/{parent_sha}...{source_sha}")
            assert comparison is not None
            if comparison.get("status") not in {"ahead", "identical"}:
                raise PublicationError(
                    f"PR #{number} verified App commit is not based on trusted devel"
                )
            verified_matches += 1
    if verified_matches != 1:
        raise PublicationError(
            f"PR #{number} does not contain one verified App commit for its selected pins"
        )


def _reject_ambiguous_proposals(
    api: GitHubAPIProtocol,
    repository: str,
    app_slug: str,
    *,
    target_branch: str,
    superseded_number: int | None,
) -> None:
    active: list[tuple[int, str]] = []
    page = 1
    while True:
        query = f"pulls?state=open&base=devel&per_page=100&page={page}"
        raw_prs = _list(api.request("GET", query), "open coordinated upgrade PRs")
        for raw in raw_prs:
            pr = _object(raw, "open pull request")
            head_value = pr.get("head")
            if not isinstance(head_value, dict):
                continue
            branch = head_value.get("ref")
            if not isinstance(branch, str) or not (
                branch == BRANCH
                or re.fullmatch(
                    r"automation/ha-stack-upgrades/[0-9]+\.[0-9]+\.[0-9]+", branch
                )
            ):
                continue
            creator = _object(pr.get("user"), "upgrade PR creator")
            if creator.get("login") != f"{app_slug}[bot]":
                continue
            number = pr.get("number")
            if not isinstance(number, int) or number <= 0:
                raise PublicationError(
                    "GitHub returned an invalid coordinated upgrade PR number"
                )
            active.append((number, branch))
        if len(raw_prs) < 100:
            break
        page += 1
    allowed = (
        {
            (
                superseded_number,
                next(
                    (
                        branch
                        for number, branch in active
                        if number == superseded_number
                    ),
                    "",
                ),
            )
        }
        if superseded_number
        else set()
    )
    target = next((item for item in active if item[1] == target_branch), None)
    if target is not None:
        allowed.add(target)
    unexpected = [item for item in active if item not in allowed]
    if unexpected:
        links = ", ".join(
            f"https://github.com/{repository}/pull/{number}" for number, _ in unexpected
        )
        raise PublicationError(
            "multiple coordinated upgrade proposals need explicit maintainer "
            f"resolution: {links}"
        )
    if superseded_number is not None and not any(
        number == superseded_number for number, _ in active
    ):
        raise PublicationError(
            f"superseded PR #{superseded_number} is not an active coordinated proposal"
        )
