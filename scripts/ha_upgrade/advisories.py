"""Read and reconcile validated Dependabot Home Assistant proposals."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlencode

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

REPOSITORY = "dedalodaelus/home-assistant-allpowers-ble"
BASE_BRANCH = "devel"
PROPOSAL_LABEL = "ha-version-proposal"
CANDIDATE_PATH = "requirements/ha-candidate/requirements.txt"
AUTOMATION_BRANCH = "automation/ha-stack-upgrade"
VERSIONED_AUTOMATION_BRANCH = re.compile(
    r"automation/ha-stack-upgrades/([0-9]+\.[0-9]+\.[0-9]+)"
)
_VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:a[0-9]+|b[0-9]+|rc[0-9]+)?")


@dataclass(frozen=True)
class AdvisoryProposal:
    """A proposal whose GitHub identity and candidate manifest were verified."""

    number: int
    url: str
    version: HARelease
    state: str


@dataclass(frozen=True, order=True)
class HARelease:
    """Ordered stable or prerelease version in Home Assistant's package scheme."""

    major: int
    minor: int
    patch: int
    prerelease_rank: int
    prerelease_number: int
    value: str = field(compare=False)

    def __str__(self) -> str:
        return self.value


def _proposal_version(value: str) -> HARelease:
    if _VERSION_RE.fullmatch(value) is None:
        raise PublicationError("advisory proposal contains an invalid HA version")
    match = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)(?:(a|b|rc)([0-9]+))?", value)
    assert match is not None
    prerelease = match.group(4)
    rank = {"a": 0, "b": 1, "rc": 2, None: 3}[prerelease]
    return HARelease(
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        rank,
        int(match.group(5) or 0),
        value,
    )


def _candidate_version(api: GitHubAPIProtocol, head_sha: str) -> HARelease:
    commit = _api_object(api, "GET", f"git/commits/{head_sha}")
    assert commit is not None
    if commit.get("sha") != head_sha:
        raise PublicationError("advisory proposal head changed while inspecting it")
    tree = _object(commit.get("tree"), "advisory PR head tree")
    _, entries = _tree(api, _sha(tree.get("sha"), "advisory PR head tree"))
    entry = entries.get(CANDIDATE_PATH)
    if entry is None or entry.get("type") != "blob":
        raise PublicationError(
            "advisory proposal has no candidate manifest at its head"
        )
    text = _blob_text(api, entry["sha"])
    requirements = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if len(requirements) != 1 or not requirements[0].startswith("homeassistant=="):
        raise PublicationError(
            "advisory proposal candidate must select Home Assistant only"
        )
    return _proposal_version(requirements[0].partition("==")[2])


def _changed_paths(api: GitHubAPIProtocol, number: int) -> list[str]:
    paths: list[str] = []
    page = 1
    while True:
        query = urlencode({"per_page": "100", "page": str(page)})
        response = _list(
            api.request("GET", f"pulls/{number}/files?{query}"),
            "advisory PR file list",
        )
        for raw in response:
            file = _object(raw, "advisory PR file")
            filename = file.get("filename")
            status = file.get("status")
            if not isinstance(filename, str) or not isinstance(status, str):
                raise PublicationError("GitHub returned an invalid advisory PR file")
            if status not in {"added", "modified"}:
                return []
            paths.append(filename)
        if len(response) < 100:
            return paths
        page += 1


def _labels(pr: dict[str, object]) -> set[str]:
    labels = _list(pr.get("labels"), "advisory PR labels")
    result: set[str] = set()
    for raw in labels:
        label = _object(raw, "advisory PR label")
        name = label.get("name")
        if not isinstance(name, str):
            raise PublicationError("GitHub returned an invalid advisory PR label")
        result.add(name)
    return result


def _verified_proposal(
    api: GitHubAPIProtocol,
    pr: dict[str, object],
    *,
    repository: str,
) -> AdvisoryProposal | None:
    number = pr.get("number")
    state = pr.get("state")
    user = _object(pr.get("user"), "advisory PR author")
    if user.get("login") != "dependabot[bot]":
        return None
    head_value = pr.get("head")
    base_value = pr.get("base")
    if not isinstance(head_value, dict) or not isinstance(base_value, dict):
        return None
    head = head_value
    base = base_value
    head_repo_value = head.get("repo")
    base_repo_value = base.get("repo")
    # Dependabot PRs from deleted forks can remain in closed history.
    if not isinstance(head_repo_value, dict) or not isinstance(base_repo_value, dict):
        return None
    head_repo = head_repo_value
    base_repo = base_repo_value
    if (
        not isinstance(number, int)
        or number <= 0
        or state not in {"open", "closed"}
        or head_repo.get("full_name") != repository
        or base_repo.get("full_name") != repository
        or base.get("ref") != BASE_BRANCH
        or PROPOSAL_LABEL not in _labels(pr)
    ):
        return None
    head_sha = _sha(head.get("sha"), "advisory PR head")
    if _changed_paths(api, number) != [CANDIDATE_PATH]:
        return None
    version = _candidate_version(api, head_sha)
    url = pr.get("html_url")
    if not isinstance(url, str) or not url.startswith("https://github.com/"):
        raise PublicationError("GitHub returned an invalid advisory PR URL")
    return AdvisoryProposal(number, url, version, state)


def list_advisory_proposals(
    api: GitHubAPIProtocol,
    *,
    repository: str = REPOSITORY,
    state: str = "open",
) -> list[AdvisoryProposal]:
    """Return only Dependabot HA proposals validated from their actual head."""
    if state not in {"open", "closed"}:
        raise PublicationError("advisory proposal state must be open or closed")
    page = 1
    result: list[AdvisoryProposal] = []
    while True:
        query = urlencode(
            {"state": state, "base": BASE_BRANCH, "per_page": "100", "page": str(page)}
        )
        response = _list(api.request("GET", f"pulls?{query}"), "advisory PR list")
        for raw in response:
            proposal = _verified_proposal(
                api, _object(raw, "advisory PR"), repository=repository
            )
            if proposal is not None:
                result.append(proposal)
        if len(response) < 100:
            return sorted(
                result, key=lambda proposal: (proposal.version, proposal.number)
            )
        page += 1


def describe_proposals(
    api: GitHubAPIProtocol, selected_version: str, *, repository: str = REPOSITORY
) -> str:
    """Render validated open proposals and their relation to the selection."""
    selected = _proposal_version(selected_version)
    proposals = list_advisory_proposals(api, repository=repository)
    if not proposals:
        return "No validated open Home Assistant advisory proposals were found."
    rows = ["Validated Dependabot Home Assistant proposals (advisory only):"]
    for proposal in proposals:
        relation = (
            "same version"
            if proposal.version == selected
            else "potentially superseded"
            if proposal.version < selected
            else "newer; keep open"
        )
        rows.append(f"- {proposal.url} — {proposal.version} ({relation})")
    rows.append(
        f"Maintainer-selected target remains Home Assistant {selected_version}."
    )
    return "\n".join(rows)


def upgrade_pr_body(
    version: str,
    api: GitHubAPIProtocol | None = None,
    *,
    repository: str = REPOSITORY,
    source_sha: str,
    superseded_pr: int | None = None,
    superseded_head_sha: str | None = None,
) -> str:
    """Render a prepared proposal body with validated advisory links."""
    if re.fullmatch(r"[0-9a-f]{40}", source_sha) is None:
        raise PublicationError("source/preparation base must be a full Git SHA")
    summary = (
        describe_proposals(api, version, repository=repository)
        if api is not None
        else "No validated open Home Assistant advisory proposals were found."
    )
    supersession = ""
    if superseded_pr is not None:
        if (
            superseded_pr <= 0
            or superseded_head_sha is None
            or re.fullmatch(r"[0-9a-f]{40}", superseded_head_sha) is None
        ):
            raise PublicationError("superseded proposal identity is incomplete")
        supersession = (
            "## Supersedes coordinated proposal\n\n"
            f"This proposal was prepared while PR [#{superseded_pr}]"
            f"(https://github.com/{repository}/pull/{superseded_pr}) was open at head "
            f"`{superseded_head_sha}`. Review that PR and carry forward any relevant human fixes "
            "before merging this proposal. This proposal does not include or retire those fixes. "
            "The maintainer must explicitly close the previous proposal as superseded, or keep it "
            "draft while transferring its work.\n\n"
        )
    return (
        "## Summary\n\n"
        f"Selects Home Assistant {version} with the matching official pytest-homeassistant "
        "fixture and synchronizes HA-owned test pins from the selected component manifests. "
        "It retains the existing HACS installation floor and synchronizes README support "
        "statements in both languages and the active support-policy documentation. The selected release "
        "is the selected preparation target; compatibility is determined by the ordinary PR checks.\n\n"
        f"Prepared from trusted `devel` source/preparation base `{source_sha}`. The generated files "
        "passed generation and managed-path validation. The PR is prepared pending its ordinary CI "
        "checks; this preparation does not claim that dependency resolution, static analysis, or tests passed.\n\n"
        "Review the required PR checks before merging. This workflow never merges automatically.\n\n"
        f"{supersession}"
        "## Advisory Dependabot proposals\n\n"
        f"{summary}\n"
        "These links are informational; the explicit selected target above remains authoritative.\n"
    )


def _baseline_snapshot(api: GitHubAPIProtocol) -> tuple[str, HARelease]:
    commit_sha = _devel_ref_sha(api)
    commit = _api_object(api, "GET", f"git/commits/{commit_sha}")
    assert commit is not None
    tree = _object(commit.get("tree"), "devel tree")
    _, entries = _tree(api, _sha(tree.get("sha"), "devel tree"))
    entry = entries.get("requirements_test.txt")
    if entry is None or entry.get("type") != "blob":
        raise PublicationError("devel has no selected requirements manifest")
    version = _requirements_version(_blob_text(api, entry["sha"]), "devel")
    return commit_sha, version


def _devel_ref_sha(api: GitHubAPIProtocol) -> str:
    ref = _api_object(api, "GET", "git/ref/heads/devel")
    assert ref is not None
    object_value = _object(ref.get("object"), "devel ref")
    return _sha(object_value.get("sha"), "devel ref")


def _requirements_version(text: str, source: str) -> HARelease:
    active = re.findall(r"(?m)^homeassistant==([^\s;#]+)\s*$", text)
    fixture = re.findall(
        r"(?m)^pytest-homeassistant\[bluetooth\]==([^\s;#]+)\s*$", text
    )
    if len(active) != 1 or len(fixture) != 1 or fixture != active:
        raise PublicationError(
            f"{source} HA and official fixture pins must match exactly"
        )
    return _proposal_version(active[0])


def _version_from_commit(api: GitHubAPIProtocol, commit_sha: str) -> HARelease:
    commit = _api_object(api, "GET", f"git/commits/{commit_sha}")
    assert commit is not None
    if commit.get("sha") != commit_sha:
        raise PublicationError("coordinated upgrade head changed while inspecting it")
    tree = _object(commit.get("tree"), "coordinated upgrade head tree")
    _, entries = _tree(api, _sha(tree.get("sha"), "coordinated upgrade head tree"))
    entry = entries.get("requirements_test.txt")
    if entry is None or entry.get("type") != "blob":
        raise PublicationError("coordinated upgrade head has no requirements manifest")
    return _requirements_version(
        _blob_text(api, entry["sha"]), "coordinated upgrade head"
    )


def _same_proposal_metadata(
    validated: dict[str, object], current: dict[str, object]
) -> bool:
    """Compare all mutable identity fields used to validate an advisory PR."""
    try:
        old_head = _object(validated.get("head"), "validated advisory head")
        new_head = _object(current.get("head"), "current advisory head")
        old_head_repo = _object(old_head.get("repo"), "validated advisory head repo")
        new_head_repo = _object(new_head.get("repo"), "current advisory head repo")
        old_base = _object(validated.get("base"), "validated advisory base")
        new_base = _object(current.get("base"), "current advisory base")
        old_base_repo = _object(old_base.get("repo"), "validated advisory base repo")
        new_base_repo = _object(new_base.get("repo"), "current advisory base repo")
        return (
            validated.get("number") == current.get("number")
            and validated.get("state") == current.get("state")
            and _object(validated.get("user"), "validated advisory author").get("login")
            == _object(current.get("user"), "current advisory author").get("login")
            and old_head.get("sha") == new_head.get("sha")
            and old_head.get("ref") == new_head.get("ref")
            and old_head_repo.get("full_name") == new_head_repo.get("full_name")
            and old_base.get("ref") == new_base.get("ref")
            and old_base.get("sha") == new_base.get("sha")
            and old_base_repo.get("full_name") == new_base_repo.get("full_name")
            and _labels(validated) == _labels(current)
        )
    except PublicationError:
        return False


def _require_successful_merge_gate(api: GitHubAPIProtocol, head_sha: str) -> None:
    query = urlencode({"filter": "latest", "per_page": "100"})
    response = _api_object(api, "GET", f"commits/{head_sha}/check-runs?{query}")
    assert response is not None
    checks = _list(response.get("check_runs"), "coordinated upgrade check runs")
    gate_runs = []
    for raw in checks:
        check = _object(raw, "coordinated upgrade check run")
        if check.get("name") == "Gate all required checks":
            gate_runs.append(check)
    if not gate_runs:
        raise PublicationError(
            "coordinated upgrade has no Merge gate result on its head"
        )
    if any(not isinstance(check.get("started_at"), str) for check in gate_runs):
        raise PublicationError("coordinated upgrade Merge gate result has no timestamp")
    check = max(gate_runs, key=lambda item: str(item["started_at"]))
    if (
        check.get("head_sha") != head_sha
        or check.get("status") != "completed"
        or check.get("conclusion") != "success"
    ):
        raise PublicationError(
            "coordinated upgrade Merge gate did not succeed on its head"
        )


def _validated_merged_selection(
    api: GitHubAPIProtocol,
    pr: dict[str, object],
    app_slug: str,
    repository: str,
) -> tuple[HARelease, tuple[str, HARelease]]:
    if pr.get("state") != "closed" or pr.get("merged") is not True:
        raise PublicationError("coordinated upgrade PR is not confirmed merged")
    head = _object(pr.get("head"), "coordinated upgrade head")
    base = _object(pr.get("base"), "coordinated upgrade base")
    user = _object(pr.get("user"), "coordinated upgrade author")
    head_repo = _object(head.get("repo"), "coordinated upgrade head repository")
    base_repo = _object(base.get("repo"), "coordinated upgrade base repository")
    title = pr.get("title")
    match = re.fullmatch(
        r"build: coordinate Home Assistant (.+) test stack",
        title if isinstance(title, str) else "",
    )
    branch = head.get("ref")
    versioned_branch = (
        VERSIONED_AUTOMATION_BRANCH.fullmatch(branch)
        if isinstance(branch, str)
        else None
    )
    if (
        user.get("login") != f"{app_slug}[bot]"
        or head_repo.get("full_name") != repository
        or (branch != AUTOMATION_BRANCH and versioned_branch is None)
        or base_repo.get("full_name") != repository
        or base.get("ref") != BASE_BRANCH
        or match is None
    ):
        raise PublicationError("PR is not the trusted coordinated upgrade")
    head_sha = _sha(head.get("sha"), "coordinated upgrade head")
    if not isinstance(pr.get("merged_at"), str) or not pr.get("merged_at"):
        raise PublicationError("coordinated upgrade has no confirmed merge time")
    _require_successful_merge_gate(api, head_sha)
    selected = _proposal_version(match.group(1))
    if _version_from_commit(api, head_sha) != selected:
        raise PublicationError(
            "coordinated upgrade title does not match its immutable HA/fixture pins"
        )
    if versioned_branch is not None and versioned_branch.group(1) != selected.value:
        raise PublicationError(
            "versioned coordinated upgrade ref does not match its immutable HA/fixture pins"
        )
    baseline_snapshot = _baseline_snapshot(api)
    if baseline_snapshot[1] != selected:
        raise PublicationError("devel selected baseline does not match the merged PR")
    return selected, baseline_snapshot


def reconcile_merged_upgrade(
    api: GitHubAPIProtocol,
    coordinated_pr_number: int,
    app_slug: str,
    *,
    repository: str = REPOSITORY,
    write_api: GitHubAPIProtocol | None = None,
) -> list[str]:
    """Close only validated same/older proposals after verifying merged baseline."""
    pr = _api_object(api, "GET", f"pulls/{coordinated_pr_number}")
    assert pr is not None
    selected, baseline_snapshot = _validated_merged_selection(
        api, pr, app_slug, repository
    )

    proposals = list_advisory_proposals(api, repository=repository, state="open")
    # Also inspect closed proposals so Dependabot's own closure is an idempotent no-op.
    closed = list_advisory_proposals(api, repository=repository, state="closed")
    messages: list[str] = []
    current_by_number = {
        proposal.number: proposal for proposal in [*proposals, *closed]
    }
    for proposal in current_by_number.values():
        if proposal.version > selected:
            if proposal.state == "open":
                messages.append(
                    f"Kept newer proposal #{proposal.number} ({proposal.version}) open."
                )
            else:
                messages.append(
                    f"Observed already-closed newer proposal #{proposal.number} ({proposal.version})."
                )
            continue
        if proposal.state == "closed":
            messages.append(f"Already closed obsolete proposal #{proposal.number}.")
            continue
        latest_pr = _api_object(api, "GET", f"pulls/{proposal.number}")
        assert latest_pr is not None
        latest = _verified_proposal(api, latest_pr, repository=repository)
        if latest is None:
            messages.append(
                f"Left changed or no-longer-eligible proposal #{proposal.number} open."
            )
            continue
        if latest.state == "closed":
            messages.append(f"Already closed obsolete proposal #{proposal.number}.")
            continue
        if latest.version > selected:
            messages.append(f"Kept newer proposal #{latest.number} ({latest.version}).")
            continue
        if _devel_ref_sha(api) != baseline_snapshot[0]:
            raise PublicationError(
                "devel baseline changed during proposal reconciliation"
            )
        final_pr = _api_object(api, "GET", f"pulls/{latest.number}")
        assert final_pr is not None
        if not _same_proposal_metadata(latest_pr, final_pr):
            messages.append(f"Left changed advisory proposal #{latest.number} open.")
            continue
        if final_pr.get("state") != "open":
            messages.append(f"Observed no-longer-open advisory #{latest.number}.")
            continue
        result = _api_object(
            write_api or api,
            "PATCH",
            f"pulls/{latest.number}",
            {"state": "closed"},
        )
        assert result is not None
        if result.get("state") != "closed":
            raise PublicationError(
                f"GitHub did not confirm closure of advisory proposal #{latest.number}"
            )
        messages.append(
            f"Closed obsolete proposal #{latest.number} ({latest.version})."
        )
    if not messages:
        messages.append("No obsolete Home Assistant advisory proposals were found.")
    return messages
