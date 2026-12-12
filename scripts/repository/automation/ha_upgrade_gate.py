"""Validate coordinated Home Assistant baseline changes in pull requests."""

from __future__ import annotations

from scripts._shared.github_api import GitHubApiError as GateError
from scripts.repository.automation.merge_gate_evidence import GitHubApi, _mapping
from scripts.repository.ha_upgrade.version import validate_upgrade_transition


def validate_ha_upgrade_pr(
    api: GitHubApi,
    number: int,
    base_ref: str,
    head_ref: str,
    base_sha: str,
    head_sha: str,
    base_repo: object,
    head_repo: object,
) -> None:
    """Require a forward coherent HA stack and stable PR identity."""
    try:
        baseline = api.content("requirements_test.txt", "devel")
        candidate = api.content("requirements_test.txt", head_sha)
        validate_upgrade_transition(
            baseline,
            candidate,
            source="coordinated upgrade PR",
            head_ref=head_ref,
        )
    except (GateError, ValueError) as error:
        raise GateError(f"Home Assistant upgrade validation failed: {error}") from error

    current = api.pull_request(number)
    current_base = _mapping(current.get("base"))
    current_head = _mapping(current.get("head"))
    identity_changed = (
        _mapping(current_base.get("repo")).get("full_name") != base_repo
        or _mapping(current_head.get("repo")).get("full_name") != head_repo
    )
    if (
        current_base.get("ref") != base_ref
        or current_head.get("ref") != head_ref
        or current_base.get("sha") != base_sha
        or current_head.get("sha") != head_sha
        or identity_changed
    ):
        raise GateError(
            "PR refs moved during Home Assistant upgrade validation; rerun the merge gate."
        )
