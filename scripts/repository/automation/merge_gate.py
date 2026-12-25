#!/usr/bin/env python3
"""Enforce pull request policy and wait for checks tied to exact PR revisions."""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts._shared.github_api import (
    GitHubApiClient as RestGitHubApi,
)
from scripts._shared.github_api import (
    GitHubApiError as GateError,
)
from scripts.repository.automation.merge_gate_evidence import (
    NONTERMINAL_STATUSES,
    REQUIRED_WORKFLOWS,
    WORKFLOW_RUN_STATUSES,
    GitHubApi,
    _current_workflow_run,
    _job_for_current_attempt,
    _mapping,
    _workflow_run_id,
)
from scripts.repository.automation.ha_upgrade_gate import validate_ha_upgrade_pr
from scripts.repository.automation.merge_gate_evidence import (
    REQUIRED_EVIDENCE_IDS as REQUIRED_EVIDENCE_IDS,
)
from scripts.repository.automation.merge_gate_evidence import (
    WORKFLOW_PATHS as WORKFLOW_PATHS,
)
from scripts.repository.automation.promotion_metadata import (
    INTEGRATION_MANIFEST,
    MetadataError,
    validate_gate_release_metadata,
    validate_release_file_changes,
)

REQUIRED_CHECKS = (
    "Python, tests, and release validation",
    "HACS validation",
    "Home Assistant Hassfest",
    "Validate title",
    "Review dependency changes",
    "Analyze Python",
)
REQUIRED_CHECK_CONCLUSIONS = {
    "Python, tests, and release validation": frozenset({"success"}),
    "HACS validation": frozenset({"success"}),
    "Home Assistant Hassfest": frozenset({"success"}),
    "Validate title": frozenset({"success"}),
    "Review dependency changes": frozenset({"success"}),
    "Analyze Python": frozenset({"success"}),
    "HIL qualification (opt-in)": frozenset({"success"}),
}
POLL_INTERVAL_SECONDS = 15
TIMEOUT_SECONDS = 30 * 60
MISSING_CHECKS_GRACE_SECONDS = 10 * 60


def _validate_release_metadata(
    api: GitHubApi,
    base_sha: str,
    head_sha: str,
    allow_newer: bool,
    head_repository: str | None = None,
) -> None:
    def json_at(path: str, ref: str, repository: str | None = None) -> Any:
        try:
            return json.loads(api.content(path, ref, repository))
        except json.JSONDecodeError as error:
            raise GateError(f"Invalid JSON in {path} at {ref}.") from error

    validate_gate_release_metadata(
        base_integration=json_at(
            "custom_components/allpowers_ble/manifest.json", base_sha
        ),
        head_integration=json_at(
            "custom_components/allpowers_ble/manifest.json", head_sha, head_repository
        ),
        base_release=json_at(".release-please-manifest.json", base_sha),
        head_release=json_at(
            ".release-please-manifest.json", head_sha, head_repository
        ),
        base_changelog=api.content("CHANGELOG.md", base_sha),
        head_changelog=api.content("CHANGELOG.md", head_sha, head_repository),
        allow_newer=allow_newer,
    )


def _check_policy(
    api: GitHubApi,
    event: dict[str, Any],
    owner: str,
    repo: str,
    *,
    tested_sha: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], bool, bool]:
    pr = event.get("pull_request")
    if not isinstance(pr, dict):
        raise GateError("This workflow only supports pull_request events.")
    base = _mapping(pr.get("base"))
    head = _mapping(pr.get("head"))
    base_ref = str(base.get("ref") or "")
    head_ref = str(head.get("ref") or "")
    head_sha = str(head.get("sha") or "")
    base_sha = str(base.get("sha") or "")
    number = pr.get("number")
    if (
        isinstance(number, bool)
        or not isinstance(number, int)
        or not head_sha
        or not base_sha
    ):
        raise GateError("PR event is missing its number or immutable base/head SHA.")

    author = _mapping(pr.get("user"))
    author_login = str(author.get("login") or "")
    author_type = str(author.get("type") or "")
    is_hotfix = head_ref.startswith("hotfix/")
    is_release_please = head_ref.startswith("release-please--")
    is_approved_bot = author_type == "Bot" and author_login in {
        "github-actions[bot]",
        "release-please[bot]",
    }

    if (
        base_ref == "main"
        and head_ref != "devel"
        and not is_hotfix
        and not is_release_please
    ):
        raise GateError(
            "PRs targeting main must come from 'devel', 'hotfix/*', or "
            f"'release-please--*'. Current source: '{head_ref}'."
        )
    if base_ref == "main" and is_release_please and not is_approved_bot:
        raise GateError(
            f"PRs from 'release-please--*' to main must be authored by an approved bot. "
            f"Current author: '{author_login}' ({author_type or 'unknown'})."
        )
    if base_ref == "main" and is_hotfix:
        comparison = api.compare("main", head_sha)
        if comparison.get("status") not in {"ahead", "identical"}:
            raise GateError(
                f"Hotfix branch '{head_ref}' must be based on 'main'. Create hotfix branches from 'main'."
            )

    files = api.pull_request_files(number)
    if not isinstance(files, list) or any(
        not isinstance(file, dict)
        or not isinstance(file.get("filename"), str)
        or file.get("previous_filename") is not None
        and not isinstance(file.get("previous_filename"), str)
        for file in files
    ):
        raise GateError("GitHub returned a malformed pull request file list.")
    repository_name = f"{owner}/{repo}"
    base_repo = _mapping(base.get("repo")).get("full_name")
    head_repo = _mapping(head.get("repo")).get("full_name")
    if (
        base_ref == "main"
        and is_release_please
        and (base_repo != repository_name or head_repo != repository_name)
    ):
        raise GateError(
            "Release Please PRs targeting main must use the same target repository "
            "for both base and head."
        )
    is_sync = (
        base_ref == "devel"
        and head_ref == "main"
        and base_repo == repository_name
        and head_repo == repository_name
    )
    is_promotion = base_ref == "main" and head_ref == "devel"
    release_please_update = base_ref == "main" and is_release_please
    changed_paths = {
        path
        for file in files
        for path in (file.get("filename"), file.get("previous_filename"))
        if isinstance(path, str)
    }
    if "requirements_test.txt" in changed_paths:
        upgrade_test_sha = tested_sha or str(pr.get("merge_commit_sha") or "")
        if not upgrade_test_sha:
            raise GateError(
                "Home Assistant baseline validation requires the exact tested merge SHA."
            )
        validate_ha_upgrade_pr(
            api,
            number,
            base_ref,
            head_ref,
            base_sha,
            head_sha,
            upgrade_test_sha,
            base_repo,
            head_repo,
            repository_name,
        )
    manifest_deleted_or_renamed = any(
        file.get("filename") == INTEGRATION_MANIFEST
        and file.get("status") in {"removed", "renamed"}
        or file.get("previous_filename") == INTEGRATION_MANIFEST
        for file in files
    )
    if manifest_deleted_or_renamed:
        changed_paths.add(f"{INTEGRATION_MANIFEST} (removed)")
    try:
        validate_release_file_changes(
            changed_paths,
            base_ref,
            head_ref,
            same_repository_sync=is_sync,
        )
    except MetadataError as error:
        raise GateError(str(error)) from error

    manifest_changed = INTEGRATION_MANIFEST in changed_paths
    if manifest_changed and not (is_sync or is_promotion or release_please_update):
        if not isinstance(head_repo, str) or not head_repo:
            raise GateError(
                "Head repository identity is required to validate manifest changes."
            )

    _validate_release_pr_metadata(
        api,
        number,
        base_ref,
        head_ref,
        base_sha,
        head_sha,
        base_repo,
        head_repo,
        repository_name,
        is_sync=is_sync,
        is_promotion=is_promotion,
        release_please_update=release_please_update,
        manifest_changed=manifest_changed,
    )

    return pr, files, is_sync, is_promotion


def _validate_release_pr_metadata(
    api: GitHubApi,
    number: int,
    base_ref: str,
    head_ref: str,
    base_sha: str,
    head_sha: str,
    base_repo: object,
    head_repo: object,
    repository_name: str,
    *,
    is_sync: bool,
    is_promotion: bool,
    release_please_update: bool,
    manifest_changed: bool,
) -> None:
    if not (is_sync or is_promotion or release_please_update or manifest_changed):
        return
    try:
        _validate_release_metadata(
            api,
            base_sha,
            head_sha,
            allow_newer=is_sync or release_please_update,
            head_repository=(
                head_repo
                if isinstance(head_repo, str) and head_repo != repository_name
                else None
            ),
        )
    except MetadataError as error:
        raise GateError(f"Release metadata validation failed: {error}") from error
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
            "PR refs moved during release metadata validation; rerun the merge gate."
        )


def _applicable_workflow_runs(
    runs: list[Any],
    api: GitHubApi,
    owner: str,
    repo: str,
    number: int,
    base_sha: str,
    head_sha: str,
    tested_sha: str,
) -> tuple[
    dict[int, dict[str, Any]],
    dict[str, dict[int, tuple[dict[str, Any], list[dict[str, Any]]]]],
]:
    workflow_cache: dict[int, dict[str, Any]] = {}
    applicable: dict[str, dict[int, tuple[dict[str, Any], list[dict[str, Any]]]]] = {}
    for candidate in runs:
        if not isinstance(candidate, dict):
            raise GateError("GitHub returned a malformed check-run entry.")
        check_name = candidate.get("name")
        if (
            candidate.get("head_sha") != head_sha
            or not isinstance(check_name, str)
            or check_name not in REQUIRED_WORKFLOWS
        ):
            continue
        candidate_id = candidate.get("id")
        if (
            isinstance(candidate_id, bool)
            or not isinstance(candidate_id, int)
            or candidate_id <= 0
        ):
            raise GateError(f"Check {check_name!r} has a missing or invalid ID.")
        run_id = _workflow_run_id(candidate.get("details_url"), owner, repo)
        if run_id is None:
            continue
        check_runs = applicable.get(check_name)
        if check_runs is None or run_id not in check_runs:
            revision = _current_workflow_run(
                api,
                candidate,
                owner,
                repo,
                number,
                base_sha,
                head_sha,
                tested_sha,
                check_name,
                workflow_cache,
            )
            if revision is None:
                continue
            check_runs = applicable.setdefault(check_name, {})
            check_runs[run_id] = (revision, [])
        check_runs[run_id][1].append(candidate)
    return workflow_cache, applicable


def _select_latest_workflow_checks(
    applicable: dict[str, dict[int, tuple[dict[str, Any], list[dict[str, Any]]]]],
    api: GitHubApi,
    owner: str,
    repo: str,
) -> tuple[
    dict[str, dict[str, Any]], dict[str, tuple[int, int]], dict[str, dict[str, Any]]
]:
    latest: dict[str, dict[str, Any]] = {}
    selected_attempts: dict[str, tuple[int, int]] = {}
    selected_runs: dict[str, dict[str, Any]] = {}
    for name, runs_by_id in applicable.items():
        selected_run_id = max(
            runs_by_id,
            key=lambda run_id: (runs_by_id[run_id][0]["run_number"], run_id),
        )
        run_metadata, selected_check_runs = runs_by_id[selected_run_id]
        attempt = run_metadata["run_attempt"]
        selected_attempts[name] = (selected_run_id, attempt)
        selected_runs[name] = run_metadata
        job = _job_for_current_attempt(
            api,
            owner,
            repo,
            selected_run_id,
            attempt,
            name,
            selected_check_runs,
        )
        if job is not None:
            latest[name] = job
    return latest, selected_attempts, selected_runs


def _changed_attempts(
    selected_attempts: dict[str, tuple[int, int]],
    selected_runs: dict[str, dict[str, Any]],
    api: GitHubApi,
    head_sha: str,
) -> list[str]:
    changed = []
    for name, (run_id, attempt) in selected_attempts.items():
        current_run = api.workflow_run(run_id)
        if not isinstance(current_run, dict):
            raise GateError("GitHub returned a malformed Actions workflow run.")
        current_attempt = current_run.get("run_attempt")
        selected_run = selected_runs[name]
        if (
            isinstance(current_attempt, bool)
            or not isinstance(current_attempt, int)
            or current_attempt <= 0
            or current_attempt != attempt
            or current_run.get("id") != run_id
            or current_run.get("workflow_id") != selected_run.get("workflow_id")
            or current_run.get("head_sha") != head_sha
            or current_run.get("display_title") != selected_run.get("display_title")
        ):
            changed.append(
                f"{name} (workflow run {run_id} attempt/evidence changed "
                f"from {attempt} to {current_attempt!r})"
            )
    return changed


def _classify_required_checks(
    required: list[str],
    title_was_edited: bool,
    latest: dict[str, dict[str, Any]],
    selected_runs: dict[str, dict[str, Any]],
) -> tuple[list[str], list[str], list[str]]:
    missing: list[str] = []
    pending: list[str] = []
    failed: list[str] = []
    for name in required:
        if name == "Validate title" and title_was_edited:
            continue
        check = latest.get(name)
        if check is None:
            selected = selected_runs.get(name)
            if selected is not None and selected.get("status") in NONTERMINAL_STATUSES:
                pending.append(f"{name} (current attempt job not yet available)")
            else:
                missing.append(name)
            continue
        status = check.get("status")
        if not isinstance(status, str) or status not in WORKFLOW_RUN_STATUSES:
            raise GateError(f"Required check {name} has malformed status {status!r}.")
        if status in NONTERMINAL_STATUSES:
            pending.append(f"{name} ({status})")
        else:
            accepted_conclusions = REQUIRED_CHECK_CONCLUSIONS.get(name)
            if accepted_conclusions is None:
                raise GateError(f"Required check {name} has no conclusion policy.")
            if check.get("conclusion") not in accepted_conclusions:
                failed.append(f"{name} ({check.get('conclusion') or 'unknown'})")
    return missing, pending, failed


def run_gate(
    event: dict[str, Any],
    api: GitHubApi,
    owner: str,
    repo: str,
    *,
    tested_sha: str | None = None,
    require_hil_stable: bool = False,
    log: Callable[[str], None] = print,
    now: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Validate policy and wait until each required check passes for this PR."""
    event_pr = _mapping(event.get("pull_request"))
    tested_sha = tested_sha or str(event_pr.get("merge_commit_sha") or "")
    pr, _files, _is_sync, _is_promotion = _check_policy(
        api, event, owner, repo, tested_sha=tested_sha or None
    )
    if pr.get("draft") is True:
        log("Draft PR detected. Skipping strict gate until ready for review.")
        return

    base = _mapping(pr.get("base"))
    head = _mapping(pr.get("head"))
    number = int(pr["number"])
    base_ref = str(base.get("ref") or "")
    base_sha = str(base.get("sha") or "")
    head_sha = str(head.get("sha") or "")
    tested_sha = tested_sha or str(pr.get("merge_commit_sha") or "")
    if not tested_sha:
        raise GateError("Event is missing the immutable pull request merge revision.")
    title_was_edited = "title" in _mapping(event.get("changes"))
    required = list(REQUIRED_CHECKS)
    if base_ref == "main" and require_hil_stable:
        required.append("HIL qualification (opt-in)")
        log("REQUIRE_HIL_STABLE_GATE=true; enforcing HIL qualification check.")

    started = now()
    while True:
        elapsed = now() - started
        if elapsed > TIMEOUT_SECONDS:
            raise GateError("Timeout waiting for required checks to complete.")

        runs = api.check_runs(head_sha)
        if not isinstance(runs, list):
            raise GateError("GitHub returned a malformed check-run list.")
        _, applicable = _applicable_workflow_runs(
            runs, api, owner, repo, number, base_sha, head_sha, tested_sha
        )
        latest, selected_attempts, selected_runs = _select_latest_workflow_checks(
            applicable, api, owner, repo
        )
        changed_attempts = _changed_attempts(
            selected_attempts, selected_runs, api, head_sha
        )
        if changed_attempts:
            log("Pending: " + ", ".join(changed_attempts))
            sleep(POLL_INTERVAL_SECONDS)
            continue

        missing, pending, failed = _classify_required_checks(
            required, title_was_edited, latest, selected_runs
        )

        log(f"PR #{number} base SHA: {base_sha}")
        log(f"PR #{number} head SHA: {head_sha}")
        if missing:
            log("Missing: " + ", ".join(missing))
        if pending:
            log("Pending: " + ", ".join(pending))
        if failed:
            log("Failed: " + ", ".join(failed))
            raise GateError("Required checks failed: " + "; ".join(failed))
        if missing and elapsed >= MISSING_CHECKS_GRACE_SECONDS:
            discovered = ", ".join(sorted(latest)) or "none"
            raise GateError(
                "Missing required checks after 10 minutes: "
                + ", ".join(missing)
                + f". Discovered checks: {discovered}. If checks were renamed, update REQUIRED_CHECKS in scripts/merge_gate.py."
            )
        if not missing and not pending:
            current = api.pull_request(number)
            current_base = _mapping(current.get("base"))
            current_head = _mapping(current.get("head"))
            if (
                current.get("title") != pr.get("title")
                or current_base.get("ref") != base_ref
                or current_head.get("ref") != str(head.get("ref") or "")
                or current_base.get("sha") != base_sha
                or current_head.get("sha") != head_sha
                or _mapping(current_base.get("repo")).get("full_name")
                != _mapping(base.get("repo")).get("full_name")
                or _mapping(current_head.get("repo")).get("full_name")
                != _mapping(head.get("repo")).get("full_name")
            ):
                raise GateError(
                    "PR title, refs, repository identity, or base/head commits changed while required checks were being validated; rerun the merge gate."
                )
            log("All required checks completed successfully.")
            return
        sleep(POLL_INTERVAL_SECONDS)


def main() -> int:
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not event_path or "/" not in repository:
        print("GITHUB_EVENT_PATH and GITHUB_REPOSITORY are required.", file=sys.stderr)
        return 2
    owner, repo = repository.split("/", 1)
    try:
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        if not isinstance(event, dict):
            raise GateError("GitHub event payload must be a JSON object.")
        api = RestGitHubApi(
            owner,
            repo,
            os.environ.get("GITHUB_TOKEN", ""),
            os.environ.get("GITHUB_API_URL", "https://api.github.com"),
        )
        run_gate(
            event,
            api,
            owner,
            repo,
            tested_sha=os.environ.get("GITHUB_SHA", ""),
            require_hil_stable=os.environ.get(
                "REQUIRE_HIL_STABLE_GATE", "false"
            ).lower()
            == "true",
        )
    except (OSError, json.JSONDecodeError, GateError, MetadataError) as error:
        print(f"Merge gate failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
