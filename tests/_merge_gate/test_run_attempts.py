"""Behavioral tests for the Python policy module used by Merge gate."""

from __future__ import annotations

import json
from typing import Any

import pytest

from scripts import merge_gate
from scripts.merge_gate import (
    GateError,
    REQUIRED_CHECKS,
    REQUIRED_EVIDENCE_IDS,
    REQUIRED_WORKFLOWS,
    run_gate,
)

BASE_SHA = "base-current"
HEAD_SHA = "head-current"
TESTED_SHA = "merge-current"
PR_NUMBER = 396
OWNER = "owner"
REPO = "repo"


def _heading(version: str) -> str:
    return f"## [{version}](https://example.test/compare/previous...{version})"


class FakeApi:
    def __init__(
        self,
        *,
        base_ref: str = "devel",
        head_ref: str = "main",
        base_sha: str = BASE_SHA,
        head_sha: str = HEAD_SHA,
        base_version: str = "1.0.0",
        head_version: str = "1.2.0",
        base_repo: str | None = f"{OWNER}/{REPO}",
        head_repo: str | None = f"{OWNER}/{REPO}",
        files: list[dict[str, Any]] | None = None,
    ) -> None:
        self.base_ref = base_ref
        self.head_ref = head_ref
        self.base_sha = base_sha
        self.head_sha = head_sha
        self.base_version = base_version
        self.head_version = head_version
        self.base_repo = base_repo
        self.head_repo = head_repo
        self.files = files or []
        self.runs = self._success_runs()
        self.contents = self._metadata_contents()
        self.current_pr_overrides: dict[str, Any] = {}
        self.run_pages: list[list[dict[str, Any]]] | None = None

    def _metadata_contents(self) -> dict[tuple[str, str], str]:
        base_changelog = f"# Changelog\n\n{_heading(self.base_version)}\n"
        head_changelog = (
            f"# Changelog\n\n{_heading(self.head_version)}\n"
            f"\n{_heading(self.base_version)}\n"
        )
        return {
            (
                self.base_sha,
                "custom_components/allpowers_ble/manifest.json",
            ): json.dumps({"version": self.base_version}),
            (
                self.head_sha,
                "custom_components/allpowers_ble/manifest.json",
            ): json.dumps({"version": self.head_version}),
            (self.base_sha, ".release-please-manifest.json"): json.dumps(
                {".": self.base_version}
            ),
            (self.head_sha, ".release-please-manifest.json"): json.dumps(
                {".": self.head_version}
            ),
            (self.base_sha, "CHANGELOG.md"): base_changelog,
            (self.head_sha, "CHANGELOG.md"): head_changelog,
        }

    def _success_runs(self) -> list[dict[str, Any]]:
        values = []
        self.workflow_runs = {}
        self.workflows = {}
        self.workflow_jobs = {}
        for index, name in enumerate(REQUIRED_CHECKS, start=10):
            workflow_id = index + 1000
            association = {
                "number": PR_NUMBER,
                "base": {"sha": self.base_sha},
                "head": {"sha": self.head_sha},
            }
            self.workflow_runs[workflow_id] = {
                "event": "pull_request",
                "id": workflow_id,
                "workflow_id": workflow_id,
                "run_number": index,
                "run_attempt": 1,
                "status": "completed",
                "head_sha": self.head_sha,
                "display_title": (
                    f"evidence w={REQUIRED_EVIDENCE_IDS[name][0]} "
                    f"j={REQUIRED_EVIDENCE_IDS[name][1]} pr={PR_NUMBER} "
                    f"r={OWNER}/{REPO} b={self.base_sha} h={self.head_sha} "
                    f"s={TESTED_SHA}"
                ),
            }
            workflow_name = REQUIRED_WORKFLOWS[name]
            self.workflows[workflow_id] = {
                "name": workflow_name,
                "path": merge_gate.WORKFLOW_PATHS[workflow_name],
            }
            values.append(
                {
                    "id": index,
                    "name": name,
                    "head_sha": self.head_sha,
                    "status": "completed",
                    "conclusion": "success",
                    "pull_requests": [association],
                    "details_url": (
                        f"https://github.com/{OWNER}/{REPO}/actions/runs/"
                        f"{workflow_id}/job/1"
                    ),
                }
            )
            self.workflow_jobs[(workflow_id, 1)] = [
                {
                    "id": workflow_id + 10000,
                    "run_id": workflow_id,
                    "run_attempt": 1,
                    "name": name,
                    "status": "completed",
                    "conclusion": "success",
                    "check_run_url": (
                        f"https://api.github.com/repos/{OWNER}/{REPO}/check-runs/{index}"
                    ),
                }
            ]
        return values

    def pull_request(self, number: int) -> dict[str, Any]:
        assert number == PR_NUMBER
        value = {
            "number": number,
            "merge_commit_sha": TESTED_SHA,
            "title": "chore(ci): synchronize main into devel",
            "draft": False,
            "user": {"login": "maintainer", "type": "User"},
            "base": {
                "ref": self.base_ref,
                "sha": self.base_sha,
                "repo": {"full_name": self.base_repo},
            },
            "head": {
                "ref": self.head_ref,
                "sha": self.head_sha,
                "repo": {"full_name": self.head_repo},
            },
        }
        value.update(self.current_pr_overrides)
        return value

    def pull_request_files(self, number: int) -> list[dict[str, Any]]:
        assert number == PR_NUMBER
        return self.files

    def compare(self, base: str, head: str) -> dict[str, Any]:
        assert (base, head) == ("main", self.head_sha)
        return {"status": "ahead"}

    def content(
        self, path: str, ref: str, repository_full_name: str | None = None
    ) -> str:
        try:
            return self.contents[(ref, path)]
        except KeyError as error:
            raise GateError(f"GitHub returned no file at {ref}:{path}") from error

    def check_runs(self, ref: str) -> list[dict[str, Any]]:
        assert ref == self.head_sha
        if self.run_pages is not None:
            return (
                self.run_pages.pop(0) if len(self.run_pages) > 1 else self.run_pages[0]
            )
        return self.runs

    def workflow_run(self, run_id: int) -> dict[str, Any]:
        return self.workflow_runs[run_id]

    def workflow(self, workflow_id: int) -> dict[str, Any]:
        return self.workflows[workflow_id]

    def workflow_run_attempt_jobs(
        self, run_id: int, attempt: int
    ) -> list[dict[str, Any]]:
        return self.workflow_jobs.get((run_id, attempt), [])


def _event(api: FakeApi, *, action: str = "opened") -> dict[str, Any]:
    return {
        "action": action,
        "pull_request": api.pull_request(PR_NUMBER),
        "changes": {"title": {"from": "old", "to": "new"}}
        if action == "edited"
        else {},
    }


def _run(api: FakeApi, *, action: str = "opened") -> list[str]:
    messages: list[str] = []
    run_gate(_event(api, action=action), api, OWNER, REPO, log=messages.append)
    return messages


def _add_ci_attempt(
    api: FakeApi,
    *,
    attempt: int,
    status: str,
    conclusion: str | None,
    add_check_run: bool = True,
) -> dict[str, Any]:
    run_id = 1010
    check_id = 510 + attempt
    workflow_run = api.workflow_runs[run_id]
    workflow_run["run_attempt"] = attempt
    workflow_run["status"] = "completed" if status == "completed" else "in_progress"
    candidate = {
        **next(run for run in api.runs if run["name"] == REQUIRED_CHECKS[0]),
        "id": check_id,
        "status": status,
        "conclusion": conclusion,
        "details_url": f"https://github.com/{OWNER}/{REPO}/actions/runs/{run_id}/job/{attempt}",
    }
    if add_check_run:
        api.runs.append(candidate)
    api.workflow_jobs[(run_id, attempt)] = [
        {
            "id": 20000 + attempt,
            "run_id": run_id,
            "run_attempt": attempt,
            "name": REQUIRED_CHECKS[0],
            "status": status,
            "conclusion": conclusion,
            "check_run_url": (
                f"https://api.github.com/repos/{OWNER}/{REPO}/check-runs/{check_id}"
            ),
        }
    ]
    return candidate


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def now(self) -> float:
        return self.value

    def sleep(self, seconds: float) -> None:
        self.value += seconds

    def sleep_to_missing_grace(self, _seconds: float) -> None:
        self.value = 601.0

    def sleep_to_timeout(self, _seconds: float) -> None:
        self.value = 1801.0


def _record_sleep(
    sleeps: list[float], clock: FakeClock, seconds: float, *, timeout: bool = False
) -> None:
    sleeps.append(seconds)
    if timeout:
        clock.sleep_to_timeout(seconds)
    else:
        clock.sleep(seconds)


def test_check_name_requires_its_own_workflow_evidence() -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    ci_name = REQUIRED_CHECKS[0]
    hacs_name = "HACS validation"
    ci_check = next(item for item in api.runs if item["name"] == ci_name)
    real_hacs = next(item for item in api.runs if item["name"] == hacs_name)
    api.runs.remove(real_hacs)

    ci_run_id = ci_check["id"] + 1000
    forged_check_id = 99001
    api.runs.append(
        {
            **ci_check,
            "id": forged_check_id,
            "name": hacs_name,
            "details_url": (
                f"https://github.com/{OWNER}/{REPO}/actions/runs/{ci_run_id}/job/1"
            ),
        }
    )
    api.workflow_jobs[(ci_run_id, 1)].append(
        {
            "id": 99002,
            "run_id": ci_run_id,
            "run_attempt": 1,
            "name": hacs_name,
            "status": "completed",
            "conclusion": "success",
            "check_run_url": (
                f"https://api.github.com/repos/{OWNER}/{REPO}/check-runs/"
                f"{forged_check_id}"
            ),
        }
    )
    clock = FakeClock()
    messages: list[str] = []

    with pytest.raises(GateError, match="Missing required checks after 10 minutes"):
        run_gate(
            _event(api),
            api,
            OWNER,
            REPO,
            log=messages.append,
            now=clock.now,
            sleep=clock.sleep_to_missing_grace,
        )

    assert any("Missing: HACS validation" in message for message in messages)
    assert not any(
        "All required checks completed successfully." in message for message in messages
    )


@pytest.mark.parametrize(
    "status,conclusion",
    [
        ("in_progress", None),
        ("completed", "failure"),
        ("completed", "cancelled"),
        ("completed", "timed_out"),
    ],
)
def test_newer_pending_or_failed_current_run_cannot_be_hidden(
    status: str, conclusion: str | None
) -> None:
    api = FakeApi()
    old = api.runs[0]
    newer = {
        **old,
        "id": old["id"] + 500,
        "status": status,
        "conclusion": conclusion,
        "details_url": "https://github.com/owner/repo/actions/runs/9999/job/1",
    }
    api.runs = [*api.runs, newer]
    api.workflow_runs[9999] = {
        **api.workflow_runs[old["id"] + 1000],
        "id": 9999,
        "workflow_id": api.workflow_runs[old["id"] + 1000]["workflow_id"],
        "run_number": 999,
    }
    api.workflows[9999] = api.workflows[old["id"] + 1000]
    api.workflow_jobs[(9999, 1)] = [
        {
            **api.workflow_jobs[(old["id"] + 1000, 1)][0],
            "id": 10999,
            "run_id": 9999,
            "status": status,
            "conclusion": conclusion,
            "check_run_url": "https://api.github.com/repos/owner/repo/check-runs/510",
        }
    ]
    newer["id"] = 510

    if conclusion is not None:
        with pytest.raises(GateError, match="Required checks failed"):
            _run(api)
    else:
        sleeps: list[float] = []
        ticks = iter([0.0, 0.0, 1801.0])
        with pytest.raises(GateError, match="Timeout waiting"):
            run_gate(
                _event(api),
                api,
                OWNER,
                REPO,
                log=lambda _message: None,
                now=lambda: next(ticks),
                sleep=sleeps.append,
            )
        assert sleeps == [15]


@pytest.mark.parametrize("status", ["waiting", "pending", "requested"])
def test_newer_unready_applicable_run_prevents_fallback_to_old_success(
    status: str,
) -> None:
    api = FakeApi()
    original = api.runs[0]
    run_id = 9999
    api.runs.append(
        {
            **original,
            "id": 510,
            "status": "in_progress",
            "details_url": f"https://github.com/{OWNER}/{REPO}/actions/runs/{run_id}/job/1",
        }
    )
    api.workflow_runs[run_id] = {
        **api.workflow_runs[original["id"] + 1000],
        "id": run_id,
        "run_number": 999,
        "status": status,
    }
    api.workflows[run_id] = api.workflows[original["id"] + 1000]
    clock = FakeClock()
    messages: list[str] = []

    with pytest.raises(GateError, match="Timeout waiting"):
        run_gate(
            _event(api),
            api,
            OWNER,
            REPO,
            log=messages.append,
            now=clock.now,
            sleep=clock.sleep_to_timeout,
        )
    assert any("Pending:" in message for message in messages)
    assert not any("All required checks completed" in message for message in messages)


@pytest.mark.parametrize("status", ["waiting", "pending", "requested"])
def test_unready_latest_run_is_accepted_after_its_current_job_succeeds(
    status: str,
) -> None:
    api = FakeApi()
    original = api.runs[0]
    run_id = 9999
    candidate = {
        **original,
        "id": 510,
        "details_url": f"https://github.com/{OWNER}/{REPO}/actions/runs/{run_id}/job/1",
    }
    api.runs.append(candidate)
    api.workflow_runs[run_id] = {
        **api.workflow_runs[original["id"] + 1000],
        "id": run_id,
        "run_number": 999,
        "status": status,
    }
    api.workflows[run_id] = api.workflows[original["id"] + 1000]
    clock = FakeClock()
    check_runs = api.check_runs
    calls = 0

    def complete_on_poll(ref: str) -> list[dict[str, Any]]:
        nonlocal calls
        calls += 1
        if calls == 2:
            api.workflow_runs[run_id]["status"] = "completed"
            api.workflow_jobs[(run_id, 1)] = [
                {
                    "id": 20000,
                    "run_id": run_id,
                    "run_attempt": 1,
                    "name": REQUIRED_CHECKS[0],
                    "status": "completed",
                    "conclusion": "success",
                    "check_run_url": f"https://api.github.com/repos/{OWNER}/{REPO}/check-runs/510",
                }
            ]
        return check_runs(ref)

    api.check_runs = complete_on_poll  # type: ignore[method-assign]
    messages: list[str] = []
    run_gate(
        _event(api),
        api,
        OWNER,
        REPO,
        log=messages.append,
        now=clock.now,
        sleep=clock.sleep,
    )
    assert calls == 2
    assert messages[-1] == "All required checks completed successfully."


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "mystery"),
        ("status", []),
        ("run_attempt", None),
        ("run_number", True),
    ],
)
def test_malformed_newer_applicable_run_fails_closed(field: str, value: Any) -> None:
    api = FakeApi()
    original = api.runs[0]
    run_id = 9999
    api.runs.append(
        {
            **original,
            "id": 510,
            "details_url": f"https://github.com/{OWNER}/{REPO}/actions/runs/{run_id}/job/1",
        }
    )
    api.workflow_runs[run_id] = {
        **api.workflow_runs[original["id"] + 1000],
        "id": run_id,
        "run_number": 999,
    }
    api.workflow_runs[run_id][field] = value
    api.workflows[run_id] = api.workflows[original["id"] + 1000]
    with pytest.raises(GateError, match="Applicable workflow run"):
        _run(api)


@pytest.mark.parametrize("status", ["waiting", "pending", "requested"])
def test_nonterminal_current_attempt_job_polls_until_success(status: str) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    _add_ci_attempt(api, attempt=2, status=status, conclusion=None)
    attempt_jobs = api.workflow_run_attempt_jobs
    calls = 0

    def complete_job_on_poll(run_id: int, attempt: int) -> list[dict[str, Any]]:
        nonlocal calls
        if run_id == 1010 and attempt == 2:
            calls += 1
        if run_id == 1010 and attempt == 2 and calls == 2:
            api.workflow_jobs[(run_id, attempt)][0].update(
                status="completed", conclusion="success"
            )
        return attempt_jobs(run_id, attempt)

    api.workflow_run_attempt_jobs = complete_job_on_poll  # type: ignore[method-assign]
    clock = FakeClock()
    sleeps: list[float] = []
    messages: list[str] = []
    run_gate(
        _event(api),
        api,
        OWNER,
        REPO,
        log=messages.append,
        now=clock.now,
        sleep=lambda seconds: _record_sleep(sleeps, clock, seconds),
    )
    assert calls == 2
    assert sleeps == [15]
    assert any("Pending:" in message for message in messages)
    assert messages[-1] == "All required checks completed successfully."


def test_current_attempt_job_staying_pending_cannot_satisfy_gate() -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    _add_ci_attempt(api, attempt=2, status="pending", conclusion=None)
    clock = FakeClock()
    messages: list[str] = []
    with pytest.raises(GateError, match="Timeout waiting"):
        run_gate(
            _event(api),
            api,
            OWNER,
            REPO,
            log=messages.append,
            now=clock.now,
            sleep=clock.sleep_to_timeout,
        )
    assert any(
        "Pending: Python, tests, and release validation (pending)" in msg
        for msg in messages
    )
    assert not any("All required checks completed" in msg for msg in messages)


def test_same_workflow_run_retry_without_job_does_not_reuse_attempt_one_success() -> (
    None
):
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.workflow_runs[1010]["run_attempt"] = 2
    api.workflow_runs[1010]["status"] = "in_progress"
    messages: list[str] = []
    sleeps: list[float] = []
    clock = FakeClock()

    with pytest.raises(GateError, match="Timeout waiting"):
        run_gate(
            _event(api),
            api,
            OWNER,
            REPO,
            log=messages.append,
            now=clock.now,
            sleep=lambda seconds: _record_sleep(sleeps, clock, seconds, timeout=True),
        )

    assert sleeps == [15]
    assert any(
        "Python, tests, and release validation (current attempt job not yet available)"
        in message
        for message in messages
    )
    assert not any(
        "All required checks completed successfully." in message for message in messages
    )


@pytest.mark.parametrize(
    ("status", "conclusion"),
    [
        ("in_progress", None),
        ("completed", "failure"),
        ("completed", "cancelled"),
        ("completed", "timed_out"),
    ],
)
def test_current_retry_job_controls_gate_when_all_other_checks_are_green(
    status: str, conclusion: str | None
) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    _add_ci_attempt(api, attempt=2, status=status, conclusion=conclusion)
    messages: list[str] = []
    clock = FakeClock()

    if conclusion is not None:
        with pytest.raises(GateError, match="Python, tests, and release validation"):
            run_gate(
                _event(api),
                api,
                OWNER,
                REPO,
                log=messages.append,
            )
        assert any(
            "Failed: Python, tests, and release validation" in msg for msg in messages
        )
    else:
        sleeps: list[float] = []
        with pytest.raises(GateError, match="Timeout waiting"):
            run_gate(
                _event(api),
                api,
                OWNER,
                REPO,
                log=messages.append,
                now=clock.now,
                sleep=lambda seconds: _record_sleep(
                    sleeps, clock, seconds, timeout=True
                ),
            )
        assert sleeps == [15]
        assert any(
            "Pending: Python, tests, and release validation" in msg for msg in messages
        )
    assert not any(
        "All required checks completed successfully." in msg for msg in messages
    )


def test_current_retry_job_can_transition_from_pending_to_success() -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    _add_ci_attempt(api, attempt=2, status="in_progress", conclusion=None)
    success_job = {
        **api.workflow_jobs[(1010, 2)][0],
        "status": "completed",
        "conclusion": "success",
    }
    reads = 0

    def jobs_for_attempt(run_id: int, attempt: int) -> list[dict[str, Any]]:
        nonlocal reads
        if (run_id, attempt) != (1010, 2):
            return api.workflow_jobs[(run_id, attempt)]
        reads += 1
        if reads == 1:
            return []
        api.workflow_runs[1010]["status"] = "completed"
        return [success_job]

    api.workflow_run_attempt_jobs = jobs_for_attempt  # type: ignore[method-assign]
    clock = FakeClock()
    messages: list[str] = []

    run_gate(
        _event(api),
        api,
        OWNER,
        REPO,
        log=messages.append,
        now=clock.now,
        sleep=clock.sleep,
    )

    assert reads == 2
    assert clock.value == 15
    assert any(
        "Pending: Python, tests, and release validation" in msg for msg in messages
    )
    assert messages[-1] == "All required checks completed successfully."


def test_attempt_advance_during_final_recheck_invalidates_cached_success() -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.workflow_jobs[(1010, 1)][0]["status"] = "completed"
    api.workflow_jobs[(1010, 1)][0]["conclusion"] = "success"
    run_reads: dict[int, int] = {}
    check_reads = 0
    original_workflow_run = api.workflow_run

    def workflow_run(run_id: int) -> dict[str, Any]:
        run_reads[run_id] = run_reads.get(run_id, 0) + 1
        if run_id == 1010 and run_reads[run_id] == 2:
            api.workflow_runs[1010]["run_attempt"] = 2
            api.workflow_runs[1010]["status"] = "in_progress"
        return original_workflow_run(run_id)

    def check_runs(ref: str) -> list[dict[str, Any]]:
        nonlocal check_reads
        check_reads += 1
        return api.runs

    api.workflow_run = workflow_run  # type: ignore[method-assign]
    api.check_runs = check_runs  # type: ignore[method-assign]
    messages: list[str] = []
    clock = FakeClock()
    sleeps: list[float] = []

    def advance_clock(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 1:
            clock.sleep(seconds)
        else:
            clock.sleep_to_timeout(seconds)

    with pytest.raises(GateError, match="Timeout waiting"):
        run_gate(
            _event(api),
            api,
            OWNER,
            REPO,
            log=messages.append,
            now=clock.now,
            sleep=advance_clock,
        )

    assert check_reads == 2
    assert sleeps == [15, 15]
    assert any("attempt/evidence changed from 1 to 2" in msg for msg in messages)
    assert any("current attempt job not yet available" in msg for msg in messages)
    assert not any(
        "All required checks completed successfully." in msg for msg in messages
    )


def test_latest_workflow_run_with_pending_retry_blocks_older_run_success() -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    old_ci = next(run for run in api.runs if run["name"] == REQUIRED_CHECKS[0])
    newer_run_id = 9999
    newer_check_id = 900
    api.workflow_runs[newer_run_id] = {
        **api.workflow_runs[1010],
        "id": newer_run_id,
        "run_number": 20,
        "run_attempt": 2,
        "status": "in_progress",
    }
    newer = {
        **old_ci,
        "id": newer_check_id,
        "status": "completed",
        "conclusion": "success",
        "details_url": (
            f"https://github.com/{OWNER}/{REPO}/actions/runs/{newer_run_id}/job/1"
        ),
    }
    api.runs.append(newer)
    api.workflow_jobs[(newer_run_id, 2)] = []
    messages: list[str] = []
    clock = FakeClock()

    with pytest.raises(GateError, match="Timeout waiting"):
        run_gate(
            _event(api),
            api,
            OWNER,
            REPO,
            log=messages.append,
            now=clock.now,
            sleep=clock.sleep_to_timeout,
        )

    assert any(
        "Pending: Python, tests, and release validation (current attempt job not yet available)"
        in message
        for message in messages
    )
    assert not any(
        "All required checks completed successfully." in msg for msg in messages
    )


@pytest.mark.parametrize("attempt", [None, 0, True, "2"])
def test_malformed_current_run_attempt_cannot_satisfy_gate(attempt: Any) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.workflow_runs[1010]["run_attempt"] = attempt
    clock = FakeClock()

    with pytest.raises(GateError, match="invalid run_attempt"):
        run_gate(
            _event(api),
            api,
            OWNER,
            REPO,
            log=lambda _message: None,
            now=clock.now,
            sleep=clock.sleep_to_missing_grace,
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", "unrelated job"),
        ("run_id", 9999),
        ("check_run_url", "https://api.github.com/repos/owner/repo/check-runs/9999"),
        ("id", 0),
        ("run_attempt", 1),
        ("run_attempt", None),
        ("run_attempt", True),
    ],
)
def test_job_identity_must_match_the_selected_run_attempt_and_check(
    field: str, value: Any
) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    _add_ci_attempt(api, attempt=2, status="completed", conclusion="success")
    api.workflow_jobs[(1010, 2)][0][field] = value
    clock = FakeClock()

    with pytest.raises(GateError, match="Missing required checks after 10 minutes"):
        run_gate(
            _event(api),
            api,
            OWNER,
            REPO,
            log=lambda _message: None,
            now=clock.now,
            sleep=clock.sleep_to_missing_grace,
        )


def test_attempt_jobs_api_error_fails_closed() -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.workflow_run_attempt_jobs = lambda *_args: (_ for _ in ()).throw(  # type: ignore[method-assign]
        GateError("Actions attempt endpoint unavailable")
    )

    with pytest.raises(GateError, match="attempt endpoint unavailable"):
        _run(api)
