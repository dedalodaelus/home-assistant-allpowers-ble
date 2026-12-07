"""Behavioral tests for the Python policy module used by Merge gate."""

from __future__ import annotations

import base64
import json
from email.message import Message
from typing import Any, Self
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import pytest

from scripts import github_api, merge_gate
from scripts.merge_gate import (
    GateError,
    REQUIRED_CHECKS,
    REQUIRED_EVIDENCE_IDS,
    REQUIRED_WORKFLOWS,
    RestGitHubApi,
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


def test_approved_hotfix_ancestry_is_preserved() -> None:

    hotfix = FakeApi(
        base_ref="main",
        head_ref="hotfix/security-fix",
        files=[{"filename": "README.md"}],
    )
    assert _run(hotfix)[-1] == "All required checks completed successfully."
    hotfix.compare = lambda *_args: {"status": "behind"}  # type: ignore[method-assign]
    with pytest.raises(GateError, match="must be based on 'main'"):
        _run(hotfix)


def test_mutable_associations_cannot_substitute_for_run_title_evidence() -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.runs[0]["pull_requests"] = []
    api.workflow_runs[1010]["pull_requests"] = []
    api.workflow_runs[1010]["display_title"] = "old run with rewritten associations"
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


def test_workflow_identity_comes_from_workflow_definition_not_run_name() -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    # Actions exposes the evaluated run-name as workflow_run.name. The gate
    # must use the workflow definition endpoint to identify the actual file.
    api.workflow_runs[1010]["name"] = "evidence w=ci j=quality ..."
    assert _run(api)[-1] == "All required checks completed successfully."

    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.workflows[1010]["path"] = ".github/workflows/attacker.yml"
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


@pytest.mark.parametrize(
    "details_url",
    [
        None,
        "not a url",
        "https://attacker.example/owner/repo/actions/runs/1010",
        "https://github.com/another/repo/actions/runs/1010",
        "https://github.com/owner/repo/actions/runs/",
        "https://github.com/owner/repo/actions/runs/not-a-number",
    ],
)
def test_invalid_or_mismatched_workflow_url_never_satisfies_gate(
    details_url: str | None,
) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.runs[0]["details_url"] = details_url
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


def test_missing_immutable_run_evidence_fails_closed() -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.workflow_runs[1010]["pull_requests"] = []
    api.workflow_runs[1010]["display_title"] = "rewritten associations are not evidence"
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


def test_rewritten_associations_do_not_make_old_revision_evidence_current() -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.base_sha = "advanced-base"
    rewritten = [
        {
            "number": PR_NUMBER,
            "base": {"sha": api.base_sha},
            "head": {"sha": api.head_sha},
        }
    ]
    runs: list[dict[str, Any]] = api.runs
    for check in runs:
        check["pull_requests"] = rewritten
    for workflow in api.workflow_runs.values():
        workflow["pull_requests"] = rewritten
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


def test_fork_pr_with_empty_associations_uses_bound_run_evidence() -> None:
    api = FakeApi(
        head_ref="feature/docs",
        files=[{"filename": "README.md"}],
        head_repo="fork/repo",
    )
    runs: list[dict[str, Any]] = api.runs
    for check in runs:
        check["pull_requests"] = []
    for workflow in api.workflow_runs.values():
        workflow["pull_requests"] = []
    assert _run(api)[-1] == "All required checks completed successfully."

    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.workflow_runs[1010]["pull_requests"] = [
        {
            "number": PR_NUMBER,
            "base": {"sha": "older-base"},
            "head": {"sha": HEAD_SHA},
        }
    ]
    api.workflow_runs[1010]["display_title"] = "rewritten associations are not evidence"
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


def test_api_failure_and_malformed_check_response_fail_closed() -> None:
    class MalformedCheckResponseApi(FakeApi):
        def check_runs(self, ref: str) -> list[dict[str, Any]]:
            assert ref == self.head_sha
            return ["not a check run"]  # type: ignore[list-item]

    malformed_api = MalformedCheckResponseApi(
        head_ref="feature/docs", files=[{"filename": "README.md"}]
    )
    with pytest.raises(GateError, match="malformed check-run entry"):
        _run(malformed_api)

    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])

    def denied_workflow_run(_run_id: int) -> Any:
        raise GateError("GitHub API permission denied")

    api.workflow_run = denied_workflow_run  # type: ignore[assignment]
    with pytest.raises(GateError, match="permission denied"):
        _run(api)

    api = FakeApi(head_ref="feature/docs", files=[{"filename": 42}])
    with pytest.raises(GateError, match="malformed pull request file list"):
        _run(api)

    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.runs[0]["id"] = "10"
    with pytest.raises(GateError, match="missing or invalid ID"):
        _run(api)

    api = FakeApi(head_ref="feature/docs", files=[{"filename": "README.md"}])
    api.workflow_jobs[(1010, 1)][0]["status"] = "mystery"
    with pytest.raises(GateError, match="malformed status"):
        _run(api)


def test_rest_api_paginates_check_runs_and_uses_read_only_get_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = [
        {"check_runs": [{"id": index} for index in range(100)]},
        {"check_runs": [{"id": 100}]},
    ]
    requests: list[Any] = []

    class Response:
        headers: dict[str, str] = {}

        def __init__(self, payload: dict[str, Any]) -> None:
            self.payload = payload

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(self.payload).encode()

    def fake_urlopen(request: Any, timeout: int) -> Response:
        assert timeout == 30
        requests.append(request)
        return Response(responses.pop(0))

    monkeypatch.setattr(github_api, "urlopen", fake_urlopen)
    api = RestGitHubApi(OWNER, REPO, "read-only-test-token", "https://api.github.com")

    runs = api.check_runs(HEAD_SHA)

    assert len(runs) == 101
    assert [
        parse_qs(urlparse(request.full_url).query)["page"] for request in requests
    ] == [
        ["1"],
        ["2"],
    ]
    assert all(request.get_method() == "GET" for request in requests)
    assert all(
        request.get_header("Authorization") == "Bearer read-only-test-token"
        for request in requests
    )
    assert all(
        parse_qs(urlparse(request.full_url).query)["filter"] == ["all"]
        for request in requests
    )


def test_rest_api_reads_jobs_for_the_exact_workflow_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = [
        {"jobs": [{"id": index} for index in range(100)]},
        {"jobs": [{"id": 100}]},
    ]
    requests: list[Any] = []

    class Response:
        headers: dict[str, str] = {}

        def __init__(self, payload: dict[str, Any]) -> None:
            self.payload = payload

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(self.payload).encode()

    def fake_urlopen(request: Any, timeout: int) -> Response:
        assert timeout == 30
        requests.append(request)
        return Response(responses.pop(0))

    monkeypatch.setattr(github_api, "urlopen", fake_urlopen)
    api = RestGitHubApi(OWNER, REPO, "read-only-test-token", "https://api.github.com")

    jobs = api.workflow_run_attempt_jobs(1010, 2)

    assert len(jobs) == 101
    assert [urlparse(request.full_url).path for request in requests] == [
        "/repos/owner/repo/actions/runs/1010/attempts/2/jobs",
        "/repos/owner/repo/actions/runs/1010/attempts/2/jobs",
    ]
    assert [
        parse_qs(urlparse(request.full_url).query)["page"] for request in requests
    ] == [
        ["1"],
        ["2"],
    ]
    assert all(request.get_method() == "GET" for request in requests)
    assert all(
        request.get_header("Authorization") == "Bearer read-only-test-token"
        for request in requests
    )
    with pytest.raises(GateError, match="must be positive"):
        api.workflow_run_attempt_jobs(1010, 0)


def test_rest_api_paginates_pull_request_files(monkeypatch: pytest.MonkeyPatch) -> None:
    api = RestGitHubApi(OWNER, REPO, "read-only-test-token", "https://api.github.com")
    pages = [
        [{"filename": f"file-{index}.py"} for index in range(100)],
        [{"filename": "tail.py"}],
    ]
    calls: list[dict[str, int]] = []

    def get_page(_path: str, **query: int) -> list[dict[str, str]]:
        calls.append(query)
        return pages.pop(0)

    monkeypatch.setattr(api, "_get", get_page)

    files = api.pull_request_files(PR_NUMBER)

    assert len(files) == 101
    assert [call["page"] for call in calls] == [1, 2]


def test_rest_api_malformed_response_and_permission_failure_are_actionable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Response:
        headers: dict[str, str] = {}

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def read(self) -> bytes:
            return b'{"not_check_runs": []}'

    monkeypatch.setattr(github_api, "urlopen", lambda *_args, **_kwargs: Response())
    api = RestGitHubApi(OWNER, REPO, "secret-token-sentinel", "https://api.github.com")
    with pytest.raises(GateError, match="Unexpected GitHub API response") as error:
        api.check_runs(HEAD_SHA)
    assert "secret-token-sentinel" not in str(error.value)

    def denied(request: Any, timeout: int) -> Any:
        raise HTTPError(request.full_url, 403, "Forbidden", Message(), None)

    monkeypatch.setattr(github_api, "urlopen", denied)
    with pytest.raises(GateError, match="GitHub API request failed") as error:
        api.check_runs(HEAD_SHA)
    assert "secret-token-sentinel" not in str(error.value)

    class InvalidJsonResponse(Response):
        def read(self) -> bytes:
            return b"not-json"

    monkeypatch.setattr(
        github_api,
        "urlopen",
        lambda *_args, **_kwargs: InvalidJsonResponse(),
    )
    with pytest.raises(GateError, match="GitHub API request failed"):
        api.check_runs(HEAD_SHA)


@pytest.mark.parametrize(
    ("encoding", "content", "message"),
    [
        ("none", "IyBDaGFuZ2Vsb2c=", "unsupported content encoding"),
        ("base64", "%%%", "Could not decode"),
        ("base64", "IyBDaGFuZ2Vsb2c", "Could not decode"),
    ],
)
def test_rest_api_rejects_unsupported_or_malformed_file_content(
    monkeypatch: pytest.MonkeyPatch,
    encoding: str,
    content: str,
    message: str,
) -> None:
    class Response:
        headers: dict[str, str] = {}

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {"type": "file", "encoding": encoding, "content": content}
            ).encode()

    monkeypatch.setattr(github_api, "urlopen", lambda *_args, **_kwargs: Response())
    api = RestGitHubApi(OWNER, REPO, "read-only-test-token", "https://api.github.com")

    with pytest.raises(GateError, match=message):
        api.content("CHANGELOG.md", HEAD_SHA)


def test_rest_api_content_decodes_line_wrapped_base64(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = "# Changelog\n\n## [1.2.0]\n"
    encoded = base64.b64encode(expected.encode()).decode()
    content = encoded[:12] + "\n" + encoded[12:]

    class Response:
        headers: dict[str, str] = {}

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {"type": "file", "encoding": "base64", "content": content}
            ).encode()

    monkeypatch.setattr(github_api, "urlopen", lambda *_args, **_kwargs: Response())
    api = RestGitHubApi(OWNER, REPO, "read-only-test-token", "https://api.github.com")

    assert api.content("CHANGELOG.md", HEAD_SHA) == expected


def test_rest_api_reads_fork_manifest_from_declared_head_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = RestGitHubApi(OWNER, REPO, "read-only-test-token", "https://api.github.com")
    calls: list[tuple[str, dict[str, str | int]]] = []

    def get(path: str, **query: str | int) -> dict[str, str]:
        calls.append((path, query))
        return {
            "type": "file",
            "encoding": "base64",
            "content": base64.b64encode(b'{"version":"1.0.0"}').decode(),
        }

    monkeypatch.setattr(api, "_get", get)

    assert (
        api.content(
            "custom_components/allpowers_ble/manifest.json", HEAD_SHA, "fork/repo"
        )
        == '{"version":"1.0.0"}'
    )
    assert calls == [
        (
            "/repos/fork/repo/contents/custom_components/allpowers_ble/manifest.json",
            {"ref": HEAD_SHA},
        )
    ]
