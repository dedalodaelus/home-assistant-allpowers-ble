"""Validate GitHub workflow and check provenance for merge-gate evidence."""

from __future__ import annotations

import re
from typing import Any, Protocol
from urllib.parse import urlparse

from scripts._shared.github_api import GitHubApiError as GateError

REQUIRED_WORKFLOWS = {
    "Python, tests, and release validation": "CI",
    "HACS validation": "HACS",
    "Home Assistant Hassfest": "Hassfest",
    "Validate title": "Conventional pull request title",
    "Review dependency changes": "Dependency review",
    "Analyze Python": "CodeQL",
    "HIL qualification (opt-in)": "HIL qualification",
}
WORKFLOW_PATHS = {
    "CI": ".github/workflows/ci.yml",
    "HACS": ".github/workflows/hacs.yml",
    "Hassfest": ".github/workflows/hassfest.yml",
    "Conventional pull request title": ".github/workflows/conventional-commits.yml",
    "Dependency review": ".github/workflows/dependency-review.yml",
    "CodeQL": ".github/workflows/codeql.yml",
    "HIL qualification": ".github/workflows/hil-qualification.yml",
}
REQUIRED_EVIDENCE_IDS = {
    "Python, tests, and release validation": ("ci", "quality"),
    "HACS validation": ("hacs", "validate"),
    "Home Assistant Hassfest": ("hassfest", "validate"),
    "Validate title": ("title", "validate"),
    "Review dependency changes": ("dependencies", "review"),
    "Analyze Python": ("codeql", "analyze"),
    "HIL qualification (opt-in)": ("hil", "qualification"),
}
NONTERMINAL_STATUSES = frozenset(
    {"queued", "in_progress", "waiting", "pending", "requested"}
)
WORKFLOW_RUN_STATUSES = NONTERMINAL_STATUSES | {"completed"}


class GitHubApi(Protocol):
    """Small API surface used by the gate and its focused tests."""

    def pull_request(self, number: int) -> dict[str, Any]: ...

    def pull_request_files(self, number: int) -> list[dict[str, Any]]: ...

    def compare(self, base: str, head: str) -> dict[str, Any]: ...

    def content(
        self, path: str, ref: str, repository_full_name: str | None = None
    ) -> str: ...

    def check_runs(self, ref: str) -> list[dict[str, Any]]: ...

    def workflow_run(self, run_id: int) -> dict[str, Any]: ...

    def workflow(self, workflow_id: int) -> dict[str, Any]: ...

    def workflow_run_attempt_jobs(
        self, run_id: int, attempt: int
    ) -> list[dict[str, Any]]: ...


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _workflow_run_id(details_url: Any, owner: str, repo: str) -> int | None:
    if not isinstance(details_url, str):
        return None
    parsed = urlparse(details_url)
    expected_prefix = f"/{owner}/{repo}/actions/runs/"
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
        return None
    if not parsed.path.lower().startswith(expected_prefix.lower()):
        return None
    suffix = parsed.path[len(expected_prefix) :]
    match = re.match(r"^(\d+)(?:/|$)", suffix)
    try:
        return int(match.group(1)) if match else None
    except ValueError:
        return None


def _current_workflow_run(
    api: GitHubApi,
    run: dict[str, Any],
    owner: str,
    repo: str,
    number: int,
    base_sha: str,
    head_sha: str,
    tested_sha: str,
    check_name: str,
    workflow_cache: dict[int, dict[str, Any]],
) -> dict[str, Any] | None:
    workflow_name = REQUIRED_WORKFLOWS.get(check_name)
    evidence_ids = REQUIRED_EVIDENCE_IDS.get(check_name)
    if workflow_name is None or evidence_ids is None:
        return None
    run_id = _workflow_run_id(run.get("details_url"), owner, repo)
    if run_id is None:
        return None
    workflow_run = api.workflow_run(run_id)
    if not isinstance(workflow_run, dict):
        raise GateError("GitHub returned a malformed Actions workflow run.")
    if workflow_run.get("id") != run_id:
        return None
    workflow_id = workflow_run.get("workflow_id")
    if isinstance(workflow_id, bool) or not isinstance(workflow_id, int):
        return None
    workflow = workflow_cache.get(workflow_id)
    if workflow is None:
        workflow = api.workflow(workflow_id)
        if not isinstance(workflow, dict):
            raise GateError("GitHub returned a malformed Actions workflow.")
        workflow_cache[workflow_id] = workflow
    expected = (
        f"evidence w={evidence_ids[0]} j={evidence_ids[1]} pr={number} "
        f"r={owner}/{repo} b={base_sha} h={head_sha} s={tested_sha}"
    )
    if not (
        workflow_run.get("event") == "pull_request"
        and workflow_run.get("display_title") == expected
        and workflow.get("name") == workflow_name
        and workflow.get("path") == WORKFLOW_PATHS.get(workflow_name)
        and workflow_run.get("head_sha") == head_sha
    ):
        return None
    attempt = workflow_run.get("run_attempt")
    run_number = workflow_run.get("run_number")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt <= 0:
        raise GateError(
            f"Applicable workflow run {run_id} has missing or invalid run_attempt."
        )
    if (
        isinstance(run_number, bool)
        or not isinstance(run_number, int)
        or run_number <= 0
    ):
        raise GateError(
            f"Applicable workflow run {run_id} has missing or invalid run_number."
        )
    status = workflow_run.get("status")
    if not isinstance(status, str) or status not in WORKFLOW_RUN_STATUSES:
        raise GateError(
            f"Applicable workflow run {run_id} has unknown status {status!r}."
        )
    return workflow_run


def _check_run_id_from_url(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    match = re.search(r"/check-runs/(\d+)$", urlparse(value).path)
    return int(match.group(1)) if match else None


def _job_for_current_attempt(
    api: GitHubApi,
    owner: str,
    repo: str,
    run_id: int,
    attempt: int,
    check_name: str,
    check_runs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    jobs = api.workflow_run_attempt_jobs(run_id, attempt)
    if not isinstance(jobs, list) or any(not isinstance(job, dict) for job in jobs):
        raise GateError(
            f"GitHub returned malformed jobs for workflow run {run_id} attempt {attempt}."
        )
    candidates = {
        check.get("id")
        for check in check_runs
        if _workflow_run_id(check.get("details_url"), owner, repo) == run_id
    }
    matching = [job for job in jobs if job.get("name") == check_name]
    if len(matching) > 1:
        raise GateError(
            f"Workflow run {run_id} attempt {attempt} has multiple {check_name!r} jobs."
        )
    if not matching:
        return None
    job = matching[0]
    job_id = job.get("id")
    job_run_id = job.get("run_id")
    check_run_id = _check_run_id_from_url(job.get("check_run_url"))
    if (
        isinstance(job_id, bool)
        or not isinstance(job_id, int)
        or job_id <= 0
        or isinstance(job_run_id, bool)
        or not isinstance(job_run_id, int)
        or job_run_id != run_id
        or isinstance(job.get("run_attempt"), bool)
        or not isinstance(job.get("run_attempt"), int)
        or job.get("run_attempt") != attempt
        or check_run_id is None
        or check_run_id not in candidates
    ):
        return None
    return job
