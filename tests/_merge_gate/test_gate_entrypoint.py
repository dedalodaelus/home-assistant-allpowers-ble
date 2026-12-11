"""Behavioral tests for the Python policy module used by Merge gate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from scripts.repository.automation import merge_gate
from scripts.repository.automation.merge_gate import (
    REQUIRED_CHECKS,
    REQUIRED_EVIDENCE_IDS,
    REQUIRED_WORKFLOWS,
    GateError,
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


def _assert_gate_fails(
    api: FakeApi,
    match: str,
    *,
    timeout: bool = False,
    require_hil_stable: bool = False,
) -> None:
    clock = FakeClock()
    with pytest.raises(GateError, match=match):
        run_gate(
            _event(api),
            api,
            OWNER,
            REPO,
            log=lambda _message: None,
            now=clock.now,
            sleep=clock.sleep_to_timeout if timeout else clock.sleep_to_missing_grace,
            require_hil_stable=require_hil_stable,
        )


def _add_hil_check(
    api: FakeApi,
    *,
    run_attempt: int = 1,
    job_attempt: int = 1,
    status: str = "completed",
    conclusion: str | None = "success",
) -> tuple[dict[str, Any], dict[str, Any]]:
    hil_id = 999
    name = "HIL qualification (opt-in)"
    template_id = next(iter(api.workflow_runs))
    template_run = api.workflow_runs[template_id]
    api.workflow_runs[hil_id] = {
        **template_run,
        "id": hil_id,
        "workflow_id": hil_id,
        "run_number": 999,
        "run_attempt": run_attempt,
        "status": status,
        "display_title": str(template_run["display_title"]).replace(
            "w=ci j=quality", "w=hil j=qualification"
        ),
    }
    workflow_name = REQUIRED_WORKFLOWS[name]
    api.workflows[hil_id] = {
        **api.workflows[template_id],
        "name": workflow_name,
        "path": merge_gate.WORKFLOW_PATHS[workflow_name],
    }
    job = {
        **api.workflow_jobs[(template_id, 1)][0],
        "id": 10999,
        "run_id": hil_id,
        "run_attempt": job_attempt,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "check_run_url": f"https://api.github.com/repos/{OWNER}/{REPO}/check-runs/{hil_id}",
    }
    api.workflow_jobs[(hil_id, run_attempt)] = [job]
    run = {
        **api.runs[0],
        "id": hil_id,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "details_url": f"https://github.com/{OWNER}/{REPO}/actions/runs/{hil_id}",
    }
    api.runs.append(run)
    return run, job


@pytest.mark.parametrize("first_runs", [[], "pending"])
def test_missing_or_pending_checks_can_finish_successfully(first_runs: Any) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    if first_runs == "pending":
        api.run_pages = [[{**api.runs[0], "status": "in_progress"}], api.runs]
    else:
        api.run_pages = [first_runs, api.runs]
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

    assert messages[-1] == "All required checks completed successfully."


@pytest.mark.parametrize("check_name", REQUIRED_CHECKS)
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "neutral", "skipped"])
def test_non_success_conclusions_block_each_required_check(
    check_name: str, conclusion: str
) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.runs = [
        {
            **run,
            "conclusion": conclusion
            if run["name"] == check_name
            else run["conclusion"],
        }
        for run in api.runs
    ]
    for jobs in api.workflow_jobs.values():
        if jobs[0]["name"] == check_name:
            jobs[0]["conclusion"] = conclusion

    with pytest.raises(
        GateError,
        match=f"Required checks failed:.*{check_name}",
    ):
        _run(api)


@pytest.mark.parametrize("check_name", REQUIRED_CHECKS)
def test_missing_required_check_does_not_pass(check_name: str) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.runs = [run for run in api.runs if run["name"] != check_name]
    _assert_gate_fails(api, f"Missing required checks after 10 minutes:.*{check_name}")


@pytest.mark.parametrize("check_name", REQUIRED_CHECKS)
def test_pending_required_check_does_not_pass(check_name: str) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    run = next(run for run in api.runs if run["name"] == check_name)
    run_id = int(run["details_url"].split("/runs/")[1].split("/")[0])
    run["status"] = "in_progress"
    api.workflow_runs[run_id]["status"] = "in_progress"
    job = api.workflow_jobs[(run_id, 1)][0]
    job["status"] = "in_progress"
    job["conclusion"] = None
    _assert_gate_fails(api, "Timeout waiting for required checks", timeout=True)


@pytest.mark.parametrize("check_name", REQUIRED_CHECKS)
def test_stale_attempt_cannot_satisfy_each_required_check(check_name: str) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    run = next(run for run in api.runs if run["name"] == check_name)
    run_id = int(run["details_url"].split("/runs/")[1].split("/")[0])
    api.workflow_runs[run_id]["run_attempt"] = 2
    stale_job = dict(api.workflow_jobs[(run_id, 1)][0])
    api.workflow_jobs[(run_id, 2)] = [stale_job]
    _assert_gate_fails(api, f"Missing required checks after 10 minutes:.*{check_name}")


def test_green_checks_from_push_event_do_not_satisfy_gate() -> None:
    api = FakeApi()
    api.workflow_runs[1010]["event"] = "push"
    ticks = iter([0.0, 0.0, 601.0])

    with pytest.raises(GateError, match="Missing required checks after 10 minutes"):
        run_gate(
            _event(api),
            api,
            OWNER,
            REPO,
            log=lambda _message: None,
            now=lambda: next(ticks),
            sleep=lambda _seconds: None,
        )


def test_tested_merge_sha_is_independently_required() -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    run_id = 1010
    evidence = api.workflow_runs[run_id]["display_title"]
    assert isinstance(evidence, str)
    api.workflow_runs[run_id]["display_title"] = evidence.replace(
        f"s={TESTED_SHA}", "s=other-merge"
    )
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

    api.workflow_runs[run_id]["display_title"] = evidence
    assert _run(api)[-1] == "All required checks completed successfully."


def test_gate_entry_point_reads_event_file_and_reports_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(_event(api)), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", f"{OWNER}/{REPO}")
    monkeypatch.setenv("GITHUB_SHA", TESTED_SHA)
    monkeypatch.setenv("GITHUB_TOKEN", "entrypoint-token-sentinel")
    monkeypatch.setattr(merge_gate, "RestGitHubApi", lambda *_args: api)

    assert merge_gate.main() == 0

    def denied_check_runs(_ref: str) -> Any:
        raise GateError("GitHub API check request denied")

    api.check_runs = denied_check_runs  # type: ignore[assignment]
    assert merge_gate.main() == 1
    captured = capsys.readouterr()
    assert "GitHub API check request denied" in captured.err
    assert "entrypoint-token-sentinel" not in captured.out + captured.err


def test_gate_rejects_boolean_pr_number() -> None:
    api = FakeApi()
    event = _event(api)
    event["pull_request"]["number"] = True

    with pytest.raises(GateError, match="missing its number"):
        run_gate(event, api, OWNER, REPO, log=lambda _message: None)


@pytest.mark.parametrize(
    "changed",
    [
        "title",
        "base_ref",
        "head_ref",
        "base_sha",
        "head_sha",
        "base_repo",
        "head_repo",
    ],
)
def test_pr_metadata_changes_during_polling_prevent_success(changed: str) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    original = api.pull_request
    calls = 0

    def mutate_on_final_read(number: int) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        value = original(number)
        if calls != 2:
            return value
        if changed == "title":
            value["title"] = "docs: updated title"
        elif changed == "base_ref":
            value["base"]["ref"] = "main"
        elif changed == "head_ref":
            value["head"]["ref"] = "renamed-feature"
        elif changed == "base_sha":
            value["base"]["sha"] = "new-base-sha"
        elif changed == "head_sha":
            value["head"]["sha"] = "new-head-sha"
        elif changed == "base_repo":
            value["base"]["repo"]["full_name"] = "other/repo"
        else:
            value["head"]["repo"]["full_name"] = "fork/repo"
        return value

    api.pull_request = mutate_on_final_read  # type: ignore[method-assign]

    with pytest.raises(GateError, match="repository identity|title, refs"):
        _run(api)


def test_draft_still_fails_policy_but_skips_check_polling_when_valid() -> None:
    invalid = FakeApi(
        base_ref="main",
        head_ref="feature/unrelated",
        files=[{"filename": "README.md"}],
    )
    event = _event(invalid)
    event["pull_request"]["draft"] = True
    with pytest.raises(GateError, match="must come from 'devel'"):
        run_gate(event, invalid, OWNER, REPO, log=lambda _message: None)

    valid = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    valid.runs = []
    event = _event(valid)
    event["pull_request"]["draft"] = True
    messages: list[str] = []
    run_gate(event, valid, OWNER, REPO, log=messages.append)
    assert messages == [
        "Draft PR detected. Skipping strict gate until ready for review."
    ]


def test_hil_gate_is_conditional_on_main_and_configuration() -> None:
    devel_api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    run_gate(_event(devel_api), devel_api, OWNER, REPO, require_hil_stable=True)

    api = FakeApi(
        base_ref="main",
        head_ref="devel",
        base_version="1.2.0",
        head_version="1.2.0",
        files=[{"filename": "README.md"}],
    )
    api.contents[(HEAD_SHA, "CHANGELOG.md")] = api.contents[(BASE_SHA, "CHANGELOG.md")]
    assert _run(api)[-1] == "All required checks completed successfully."

    _assert_gate_fails(
        api,
        "Missing required checks after 10 minutes:.*HIL qualification",
        require_hil_stable=True,
    )

    hil_run, hil_job = _add_hil_check(api)
    for conclusion in ("failure", "cancelled", "neutral", "skipped"):
        hil_run["conclusion"] = conclusion
        hil_job["conclusion"] = conclusion
        with pytest.raises(
            GateError,
            match=r"Required checks failed:.*HIL qualification \(opt-in\)",
        ):
            run_gate(_event(api), api, OWNER, REPO, require_hil_stable=True)
    hil_run["conclusion"] = "success"
    hil_job["conclusion"] = "success"
    run_gate(_event(api), api, OWNER, REPO, require_hil_stable=True)

    hil_run["conclusion"] = hil_job["conclusion"] = "skipped"
    _run(api)

    hil_run["status"] = "in_progress"
    hil_run["conclusion"] = None
    api.workflow_runs[999]["status"] = "in_progress"
    hil_job["status"] = "in_progress"
    hil_job["conclusion"] = None
    _assert_gate_fails(
        api,
        "Timeout waiting for required checks",
        timeout=True,
        require_hil_stable=True,
    )

    hil_run["status"] = "completed"
    hil_run["conclusion"] = "success"
    api.workflow_runs[999]["status"] = "completed"
    api.workflow_runs[999]["run_attempt"] = 2
    hil_job["status"] = "completed"
    hil_job["conclusion"] = "success"
    api.workflow_jobs[(999, 2)] = [dict(hil_job)]
    _assert_gate_fails(
        api,
        "Missing required checks after 10 minutes:.*HIL qualification",
        require_hil_stable=True,
    )


def _assert_ci_workflow_contract() -> None:
    ci_source = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    ci = yaml.load(
        ci_source,
        Loader=yaml.BaseLoader,
    )
    jobs = ci["jobs"]
    quality_job = jobs["quality"]
    assert quality_job["name"] == "Quality checks"
    ci_steps = quality_job["steps"]
    static_analysis = [
        step for step in ci_steps if step.get("id") in {"mypy", "pylint"}
    ]
    assert [step["name"] for step in static_analysis] == ["Mypy", "Pylint errors"]
    assert static_analysis[0]["run"] == "mypy"
    assert "pylint --errors-only" in static_analysis[1]["run"]
    pre_commit = next(
        step for step in ci_steps if step.get("name") == "Run pre-commit hooks"
    )
    clean_checkout = next(
        step
        for step in ci_steps
        if step.get("name") == "Require pre-commit to leave the checkout clean"
    )
    repository_validation = next(
        step for step in ci_steps if step.get("name") == "Validate repository"
    )
    candidate_validation = next(
        step for step in ci_steps if step.get("name") == "Validate HA candidate policy"
    )
    assert pre_commit["run"] == "pre-commit run --all-files"
    for token in (
        "git status --porcelain --untracked-files=all",
        "git status --short",
        "exit 1",
    ):
        assert token in clean_checkout["run"]
    assert (
        ci_steps.index(pre_commit)
        < ci_steps.index(clean_checkout)
        < ci_steps.index(repository_validation)
        < ci_steps.index(candidate_validation)
        < ci_steps.index(static_analysis[0])
    )
    hook_config = yaml.safe_load(Path(".pre-commit-config.yaml").read_text())
    local_hooks = hook_config["repos"][-1]["hooks"]
    assert {hook["id"] for hook in local_hooks} >= {"ruff-check", "ruff-format"}
    assert all(hook.get("types") == ["python"] for hook in local_hooks[-2:])
    assert (
        sum(
            step.get("run", "").strip()
            == "python scripts/validate_repository.py --skip-module-size-check --ha-candidate-checked-separately"
            for step in ci_steps
        )
        == 1
    )
    assert "--skip-module-size-check" in repository_validation["run"]
    assert (
        sum(
            "python scripts/validate_ha_candidate.py" in step.get("run", "")
            for step in ci_steps
        )
        == 1
    )
    assert ci_source.count("python scripts/validate_repository.py --clean-tree") == 4
    assert (
        ci_source.count("python scripts/validate_repository.py --release-archive") == 1
    )
    aggregate_job = jobs["quality_aggregate"]
    assert aggregate_job["name"] == "Python, tests, and release validation"
    assert aggregate_job["if"] == "always()"
    assert aggregate_job["permissions"] == {"contents": "read"}
    assert aggregate_job["needs"] == [
        "quality",
        "short_validation",
        "unit_tests",
        "real_ha_tests",
        "release_validation",
    ]
    assert aggregate_job["steps"][0]["name"] == "Check out repository"
    assert aggregate_job["steps"][1]["name"] == "Set up Python"
    assert aggregate_job["steps"][1]["with"]["python-version"] == "3.14"
    aggregate = aggregate_job["steps"][2]
    assert aggregate["name"] == "Require every CI job to succeed"
    assert aggregate["run"].startswith("python -m scripts.ci_job_aggregate")
    for dependency in aggregate_job["needs"]:
        assert f"{dependency}=${{{{ needs.{dependency}.result }}}}" in aggregate["run"]
    assert "CI_LAYOUT" not in ci_source
    assert "pytest-xdist==3.8.0" in Path("requirements_test.txt").read_text(
        encoding="utf-8"
    )
    short_job = jobs["short_validation"]
    assert short_job["name"] == "Short validation checks"
    assert "needs" not in short_job
    assert short_job["permissions"] == {"contents": "read"}
    short_steps = short_job["steps"]
    assert short_steps[0]["name"] == "Check out repository"
    assert short_steps[1]["name"] == "Set up Python"
    assert short_steps[1]["with"]["python-version"] == "3.14"
    assert short_steps[2]["name"] == "Set up uv"
    assert short_steps[3]["name"] == "Install test dependencies"
    assert "requirements_test.txt -r requirements_hil.txt" in short_steps[3]["run"]
    assert "validate_ha_candidate.py" not in "\n".join(
        step.get("run", "") for step in short_steps
    )
    assert all(
        "--skip-module-size-check" not in step.get("run", "") for step in short_steps
    )
    gate_branch = next(
        step for step in short_steps if step.get("name") == "Merge gate tests"
    )
    assert gate_branch["id"] == "merge_gate_tests"
    assert "pytest tests/_merge_gate" in gate_branch["run"]
    assert "--basetemp=.pytest-tmp-merge-gate" in gate_branch["run"]
    assert "cache_dir=.pytest_cache-merge-gate" in gate_branch["run"]
    transaction_safety = next(
        step for step in short_steps if step.get("id") == "protocol_safety"
    )
    assert "run --suite transaction-safety --simulate" in transaction_safety["run"]
    assert "--simulate \\\n" in transaction_safety["run"]
    config_flow = next(
        step for step in short_steps if step.get("id") == "config_flow_tests"
    )
    assert "tests/_config_flow" in config_flow["run"]
    assert config_flow["env"]["USE_REAL_HOMEASSISTANT"] == "0"
    assert '--junitxml="$JUNIT_FILE"' in config_flow["run"]
    qualification = next(
        step for step in short_steps if step.get("id") == "qualification"
    )
    assert "validate_hil_qualification.py" in qualification["run"]
    cli_smoke = next(step for step in short_steps if step.get("id") == "cli_smoke")
    for command in (
        "-m scripts.hil --help",
        "-m scripts.hil doctor --help",
        "-m scripts.hil onboard --help",
    ):
        assert command in cli_smoke["run"]
    assert "Deferred validations after long suites" not in ci_source
    unit_steps = jobs["unit_tests"]["steps"]
    assert jobs["unit_tests"]["strategy"]["fail-fast"] == "false"
    assert jobs["unit_tests"]["strategy"]["matrix"]["include"] == [
        {"shard": "hil-review", "selection": "tests/hil/review"},
        {
            "shard": "remaining",
            "selection": "--ignore=tests/homeassistant --ignore=tests/hil/review",
        },
    ]
    unit_branch = next(
        step
        for step in unit_steps
        if step.get("name") == "Unit and simulated transport tests"
    )
    assert 'read -r -a test_selection <<< "$UNIT_TEST_SELECTION"' in unit_branch["run"]
    assert 'pytest "${test_selection[@]}"' in unit_branch["run"]
    assert '--basetemp=".pytest-tmp-unit-$shard"' in unit_branch["run"]
    assert "cache_dir=.pytest_cache-unit-$shard" in unit_branch["run"]
    for token in (
        "--cov=custom_components/allpowers_ble",
        "--cov-branch",
        "--cov-fail-under=0",
        '--junitxml="$JUNIT_FILE"',
        "-n 4 --dist=loadfile",
    ):
        assert token in unit_branch["run"]
    upload_shards = next(
        step for step in unit_steps if step.get("name") == "Upload unit shard results"
    )
    assert "${{ github.run_attempt }}" in upload_shards["with"]["name"]
    assert upload_shards["with"]["include-hidden-files"] == "true"
    assert "junit-${{ matrix.shard }}.xml" in upload_shards["with"]["path"]
    aggregate_steps = jobs["quality_aggregate"]["steps"]
    shard_download = next(
        step
        for step in aggregate_steps
        if step.get("name") == "Download unit shard results"
    )
    assert shard_download["with"]["merge-multiple"] == "true"
    combine_step = next(
        step
        for step in aggregate_steps
        if step.get("name") == "Combine and enforce integration coverage"
    )
    assert "coverage==7.18.0" in combine_step["run"]
    assert "python -m scripts.ci_job_aggregate" in combine_step["run"]
    assert "--coverage-results-dir .ci-unit-results" in combine_step["run"]
    assert "--coverage-output coverage.xml" in combine_step["run"]
    assert "--coverage-baseline" not in combine_step["run"]
    assert (
        "coverage.xml"
        in next(
            step
            for step in aggregate_steps
            if step.get("name") == "Upload coverage report"
        )["with"]["path"]
    )
    unit_test_index = unit_steps.index(unit_branch)
    assert all(step.get("name") != "Pre-commit hooks" for step in unit_steps)
    assert (
        unit_steps.index(
            next(
                step
                for step in unit_steps
                if step.get("name") == "Validate synchronized Home Assistant test stack"
            )
        )
        < unit_test_index
    )
    real_ha_steps = jobs["real_ha_tests"]["steps"]
    assert all(
        "--skip-module-size-check" not in step.get("run", "") for step in real_ha_steps
    )
    ha_branch = next(
        step
        for step in real_ha_steps
        if step.get("name") == "Real Home Assistant lifecycle harness"
    )
    assert "pytest tests/homeassistant" in ha_branch["run"]
    assert ha_branch["env"]["USE_REAL_HOMEASSISTANT"] == "1"
    release_job = jobs["release_validation"]
    assert "needs" not in release_job
    assert "scripts/build_release.py --clean" in "\n".join(
        step.get("run", "") for step in release_job["steps"]
    )
    release_commands = "\n".join(step.get("run", "") for step in release_job["steps"])
    assert "python scripts/validate_repository.py --release-archive" in release_commands
    assert "python scripts/validate_ha_candidate.py" not in release_commands
    assert ci_steps.index(
        next(step for step in ci_steps if step.get("name") == "Validate repository")
    ) < ci_steps.index(static_analysis[0])


def test_workflow_wiring_preserves_gate_contract_without_privileged_checkout() -> None:
    path = Path(".github/workflows/merge-gate.yml")
    source = path.read_text(encoding="utf-8")
    workflow = yaml.load(source, Loader=yaml.BaseLoader)
    assert isinstance(workflow, dict)
    assert workflow["on"]["pull_request"]["types"] == [
        "opened",
        "reopened",
        "synchronize",
        "ready_for_review",
        "edited",
    ]
    for name in (
        "ci",
        "hacs",
        "hassfest",
        "codeql",
        "conventional-commits",
        "dependency-review",
        "hil-qualification",
    ):
        evidence_workflow = yaml.load(
            Path(f".github/workflows/{name}.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )
        workflow_name = {
            "ci": "CI",
            "hacs": "HACS",
            "hassfest": "Hassfest",
            "codeql": "CodeQL",
            "conventional-commits": "Conventional pull request title",
            "dependency-review": "Dependency review",
            "hil-qualification": "HIL qualification",
        }[name]
        evidence_id = REQUIRED_EVIDENCE_IDS[
            next(
                check
                for check, value in REQUIRED_WORKFLOWS.items()
                if value == workflow_name
            )
        ]
        assert evidence_workflow["run-name"].startswith(
            f"evidence w={evidence_id[0]} j={evidence_id[1]} "
        )
        assert "${{ github.sha }}" in evidence_workflow["run-name"]
        assert "github.run_attempt" not in evidence_workflow["run-name"]
        if name != "hil-qualification":
            pr_config = evidence_workflow["on"]["pull_request"]
            types = (
                pr_config.get(
                    "types", ["opened", "reopened", "synchronize", "ready_for_review"]
                )
                if isinstance(pr_config, dict)
                else ["opened", "reopened", "synchronize", "ready_for_review"]
            )
            assert "reopened" in types
    job = workflow["jobs"]["gate"]
    assert job["name"] == "Gate all required checks"
    assert job["timeout-minutes"] == "50"
    assert job["permissions"] == {
        "contents": "read",
        "checks": "read",
        "pull-requests": "read",
        "actions": "read",
    }
    steps = job["steps"]
    title_step = next(
        step for step in steps if step.get("name") == "Validate edited PR title"
    )
    checkout_step = next(
        step for step in steps if step.get("name") == "Check out pull request revision"
    )
    setup_python_step = next(
        step for step in steps if step.get("name") == "Set up Python"
    )
    python_step = next(
        step
        for step in steps
        if step.get("name") == "Wait for required checks on PR head"
    )
    assert title_step["uses"].startswith("amannn/action-semantic-pull-request@")
    assert "github.event.changes.title != null" in title_step["if"]
    assert checkout_step["with"]["ref"] == "${{ github.sha }}"
    assert checkout_step["with"]["persist-credentials"] == "false"
    assert setup_python_step["with"]["python-version"] == "3.14"
    assert python_step["run"] == "python -m scripts.merge_gate"
    assert python_step["env"]["GITHUB_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"
    assert (
        steps.index(title_step)
        < steps.index(checkout_step)
        < steps.index(setup_python_step)
        < steps.index(python_step)
    )
    assert "pull_request_target" not in source
    assert "contents: write" not in source
    assert "pull-requests: write" not in source
    assert "actions/github-script" not in source

    _assert_ci_workflow_contract()


def test_title_edit_does_not_wait_for_old_title_check() -> None:
    api = FakeApi()
    api.runs = [run for run in api.runs if run["name"] != "Validate title"]

    messages = _run(api, action="edited")

    assert messages[-1] == "All required checks completed successfully."


@pytest.mark.parametrize("change", ["base_sha", "head_sha", "base_ref", "head_repo"])
def test_refs_moving_after_metadata_validation_fails_closed(change: str) -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    original = api.pull_request
    calls = 0

    def moved(number: int) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        value = original(number)
        if calls == 2:
            if change == "base_sha":
                value["base"]["sha"] = "new-base"
            elif change == "head_sha":
                value["head"]["sha"] = "new-head"
            elif change == "base_ref":
                value["base"]["ref"] = "main"
            else:
                value["head"]["repo"]["full_name"] = "fork/repo"
        return value

    api.pull_request = moved  # type: ignore[method-assign]

    with pytest.raises(
        GateError, match="PR refs moved during release metadata validation"
    ):
        _run(api)
