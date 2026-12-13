"""Validate coordinated Home Assistant baseline changes in pull requests."""

from __future__ import annotations

import re

from scripts._shared.github_api import GitHubApiError as GateError
from scripts.repository.automation.merge_gate_evidence import GitHubApi, _mapping
from scripts.repository.ha_upgrade.version import validate_upgrade_transition

LEGACY_UPGRADE_REF = "automation/ha-stack-upgrade"
VERSIONED_UPGRADE_PREFIX = "automation/ha-stack-upgrades/"
VERSIONED_UPGRADE_REF = re.compile(
    rf"{re.escape(VERSIONED_UPGRADE_PREFIX)}[0-9]+\.[0-9]+\.[0-9]+"
)


def validate_ha_upgrade_pr(
    api: GitHubApi,
    number: int,
    base_ref: str,
    head_ref: str,
    base_sha: str,
    head_sha: str,
    tested_sha: str,
    base_repo: object,
    head_repo: object,
    repository_name: str,
) -> None:
    """Reject target regressions using exact base and tested merge contents."""
    try:
        baseline = api.content("requirements_test.txt", base_sha)
        coordinated = base_ref == "devel" and (
            head_ref == LEGACY_UPGRADE_REF
            or head_ref.startswith(VERSIONED_UPGRADE_PREFIX)
        )
        if coordinated:
            head_repository: str | None = None
            if head_repo != repository_name:
                if not isinstance(head_repo, str) or not head_repo:
                    raise GateError(
                        "Coordinated upgrade PR head repository identity is missing."
                    )
                head_repository = head_repo
            candidate = api.content(
                "requirements_test.txt",
                head_sha,
                head_repository,
            )
            validate_upgrade_transition(
                baseline,
                candidate,
                source="coordinated upgrade PR",
                head_ref=head_ref,
            )
        else:
            tested_result = api.content("requirements_test.txt", tested_sha)
            validate_upgrade_transition(
                baseline,
                tested_result,
                source="tested merge result",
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
