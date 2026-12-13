#!/usr/bin/env python3
"""Prepare a safe draft promotion PR from devel to main."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

from scripts._shared.git import (
    GIT_COMMAND_TIMEOUT_SECONDS,
    GIT_NETWORK_TIMEOUT_SECONDS,
    GitExecutionError,
    decode_git_output,
    require_success,
    run_git,
)
from scripts._shared.github_api import (
    GitHubApiError,
    client_from_env,
    validate_pull_request_url,
)
from scripts.repository.automation.promotion_metadata import validate_revisions

REMOTE = "origin"

_COMMIT_CATEGORIES = (
    ("feat", "Features"),
    ("fix", "Bug Fixes"),
    ("perf", "Performance Improvements"),
    ("refactor", "Code Refactoring"),
    ("test", "Tests"),
    ("docs", "Documentation"),
    ("ci", "Continuous Integration"),
    ("build", "Build System"),
    ("chore", "Maintenance"),
    ("revert", "Reverts"),
)
_CATEGORY_LABELS = dict(_COMMIT_CATEGORIES)
_CONVENTIONAL_SUBJECT = re.compile(
    r"^(?P<type>[a-z][a-z0-9-]*)(?:\((?P<scope>[^()\r\n]+)\))?(?P<breaking>!)?: (?P<description>.+)$"
)
_TRAILING_REFERENCES = re.compile(r"(?:\s*\(#\d+\))+\s*$")
_SPECIAL_SCOPE_LABELS = {
    "ble": "BLE",
    "ci": "CI",
    "devcontainer": "Dev Container",
    "dev-container": "Dev Container",
    "ha": "Home Assistant",
    "ha-upgrade": "Home Assistant Upgrade",
    "hil": "HIL",
    "merge-gate": "Merge Gate",
}


class PromotionError(RuntimeError):
    """A preflight or GitHub API failure that must stop PR creation."""


def _scope_label(scope: str) -> str:
    normalized = scope.strip().lower()
    if normalized in _SPECIAL_SCOPE_LABELS:
        return _SPECIAL_SCOPE_LABELS[normalized]
    return " ".join(part.capitalize() for part in re.split(r"[-_\s]+", scope.strip()))


def _format_commit_subject(subject: str) -> tuple[str, str | None]:
    """Return a categorized display subject and its readable scope, if recognized."""
    match = _CONVENTIONAL_SUBJECT.fullmatch(subject)
    if match is None or match["type"] not in _CATEGORY_LABELS:
        return subject, None

    description = match["description"]
    references = _TRAILING_REFERENCES.search(description)
    if references is not None:
        first_reference = references.start()
        numbers = re.findall(r"\(#(\d+)\)", references.group())
        description = f"{description[:first_reference].rstrip()} ({', '.join(f'#{number}' for number in numbers)})"
    if match["breaking"]:
        description = f"BREAKING: {description}"
    scope = match["scope"]
    return description, _scope_label(scope) if scope is not None else None


def _render_commit_categories(subjects: list[str]) -> str:
    """Render every commit once under its conventional category and scope."""
    categories: dict[str, list[tuple[str | None, str]]] = {
        label: [] for _, label in _COMMIT_CATEGORIES
    }
    categories["Other Changes"] = []
    for subject in subjects:
        match = _CONVENTIONAL_SUBJECT.fullmatch(subject)
        if match is None or match["type"] not in _CATEGORY_LABELS:
            categories["Other Changes"].append((None, subject))
            continue
        display, scope = _format_commit_subject(subject)
        categories[_CATEGORY_LABELS[match["type"]]].append((scope, display))

    rendered: list[str] = []
    for _, label in (*_COMMIT_CATEGORIES, ("other", "Other Changes")):
        entries = categories[label]
        if not entries:
            continue
        lines = [f"#### {label}", ""]
        unscoped = [display for scope, display in entries if scope is None]
        if unscoped:
            lines.extend(f"- {display}" for display in unscoped)
        scopes = sorted(
            {scope for scope, _ in entries if scope is not None}, key=str.casefold
        )
        for scope in scopes:
            if len(lines) > 2:
                lines.append("")
            lines.extend((f"##### {scope}", ""))
            lines.extend(
                f"- {display}"
                for entry_scope, display in entries
                if entry_scope == scope
            )
        rendered.append("\n".join(lines))
    return "\n\n".join(rendered)


def run(command: list[str], *, check: bool = True) -> str:
    """Run a command and return stdout with useful error details."""
    if not command or command[0] != "git":
        raise PromotionError("Only native Git commands are supported here.")
    args = command[1:]
    try:
        timeout = (
            GIT_NETWORK_TIMEOUT_SECONDS
            if args and args[0] in {"fetch", "ls-remote"}
            else GIT_COMMAND_TIMEOUT_SECONDS
        )
        result = run_git(args, cwd=Path.cwd(), timeout=timeout)
        output = require_success(result, args) if check else result.stdout
        return decode_git_output(output).strip()
    except GitExecutionError as error:
        raise PromotionError(str(error)) from error


def remote_refs() -> tuple[str, str]:
    """Read current main/devel SHAs directly from origin."""
    output = run(["git", "ls-remote", REMOTE, "refs/heads/main", "refs/heads/devel"])
    refs = {line.split()[1]: line.split()[0] for line in output.splitlines() if line}
    try:
        return refs["refs/heads/main"], refs["refs/heads/devel"]
    except KeyError as error:
        raise PromotionError(
            "Could not read both main and devel refs from origin."
        ) from error


def _same_repo_pr(pr: dict[str, object], owner: str, repo: str) -> bool:
    base = pr.get("base")
    head = pr.get("head")
    if not isinstance(base, dict) or not isinstance(head, dict):
        raise PromotionError("GitHub returned a PR without base/head refs.")
    repositories: list[str] = []
    for ref in (base, head):
        repository = ref.get("repo")
        full_name = (
            repository.get("full_name") if isinstance(repository, dict) else None
        )
        if not isinstance(full_name, str):
            raise PromotionError(
                "GitHub returned a PR with incomplete repository identity."
            )
        parts = full_name.split("/")
        if len(parts) != 2 or not all(parts):
            raise PromotionError(
                "GitHub returned a PR with incomplete repository identity."
            )
        repositories.append(full_name)
    expected = f"{owner}/{repo}"
    return all(repository == expected for repository in repositories)


def open_promotion() -> dict[str, object] | None:
    """Return an existing open same-repository devel-to-main PR, including drafts."""
    try:
        api = client_from_env()
        pulls = api.list_pull_requests(state="open", base="main", head="devel")
        for pr in pulls:
            base, head = pr.get("base"), pr.get("head")
            if not isinstance(base, dict) or not isinstance(head, dict):
                raise PromotionError("GitHub returned a PR without base/head refs.")
            if (
                base.get("ref") == "main"
                and head.get("ref") == "devel"
                and _same_repo_pr(pr, api.owner, api.repo)
            ):
                url = pr.get("html_url")
                draft = pr.get("draft")
                base_sha, head_sha = base.get("sha"), head.get("sha")
                number = pr.get("number")
                url = validate_pull_request_url(
                    url,
                    number,
                    owner=api.owner,
                    repo=api.repo,
                    api_url=api.api_url,
                )
                if (
                    not isinstance(draft, bool)
                    or not isinstance(base_sha, str)
                    or not base_sha
                    or not isinstance(head_sha, str)
                    or not head_sha
                ):
                    raise PromotionError(
                        "GitHub returned incomplete promotion PR details."
                    )
                return {
                    "url": url,
                    "number": number,
                    "isDraft": draft,
                    "baseSha": base_sha,
                    "headSha": head_sha,
                }
        return None
    except GitHubApiError as error:
        raise PromotionError(str(error)) from error


def inspect_promotion(
    url: str, number: int, *, api: Any | None = None
) -> dict[str, object]:
    """Fetch and validate the exact open promotion PR represented by a URL."""
    try:
        client = api or client_from_env()
        validate_pull_request_url(
            url,
            number,
            owner=client.owner,
            repo=client.repo,
            api_url=client.api_url,
        )
        pull = client.pull_request(number)
        detail_url = validate_pull_request_url(
            pull.get("html_url"),
            pull.get("number"),
            owner=client.owner,
            repo=client.repo,
            api_url=client.api_url,
        )
    except GitHubApiError as error:
        raise PromotionError(str(error)) from error
    base, head = pull.get("base"), pull.get("head")
    if not isinstance(base, dict) or not isinstance(head, dict):
        raise PromotionError("GitHub returned a promotion PR without base/head refs.")
    if (
        pull.get("number") != number
        or detail_url != url
        or base.get("ref") != "main"
        or head.get("ref") != "devel"
        or not _same_repo_pr(pull, client.owner, client.repo)
    ):
        raise PromotionError(f"Refusing unrelated or mismatched PR: {url}")
    if pull.get("state") != "open":
        raise PromotionError(f"Refusing closed promotion PR: {url}")
    base_sha, head_sha = base.get("sha"), head.get("sha")
    draft = pull.get("draft")
    if (
        not isinstance(base_sha, str)
        or not base_sha
        or not isinstance(head_sha, str)
        or not head_sha
        or not isinstance(draft, bool)
    ):
        raise PromotionError("GitHub returned incomplete promotion PR details.")
    return {
        "url": url,
        "number": number,
        "isDraft": draft,
        "baseSha": base_sha,
        "headSha": head_sha,
    }


def _existing_promotion_url(existing: dict[str, Any] | None) -> str | None:
    if not existing:
        return None
    number = existing.get("number")
    if not isinstance(number, int):
        raise PromotionError("Existing promotion PR has an invalid number")
    inspected = inspect_promotion(str(existing["url"]), number)
    return str(inspected["url"])


def _recover_create_error(
    create_error: PromotionError | GitHubApiError,
    base_sha: str,
    head_sha: str,
) -> str:
    existing = open_promotion()
    if existing:
        number = existing.get("number")
        if not isinstance(number, int):
            raise PromotionError(
                "Existing promotion PR has an invalid number"
            ) from create_error
        inspected = inspect_promotion(str(existing["url"]), number)
        if (
            inspected.get("isDraft") is True
            and inspected.get("baseSha") == base_sha
            and inspected.get("headSha") == head_sha
        ):
            return str(inspected["url"])
        raise PromotionError(
            "A promotion PR exists after the ambiguous create, but its draft or "
            "validated refs do not match this run; inspect it before retrying."
        ) from create_error
    if isinstance(create_error, PromotionError):
        raise create_error
    raise PromotionError(str(create_error)) from create_error


def render_body(template: str, base_sha: str, head_sha: str) -> str:
    """Render categorized commits and changed test paths from real Git data."""
    commit_lines = run(
        ["git", "log", "--reverse", "--format=%H%x09%s", f"{base_sha}..{head_sha}"]
    ).splitlines()
    if not commit_lines:
        raise PromotionError("Branches differ but contain no promotable commits.")
    commits = []
    for line in commit_lines:
        _, _, subject = line.partition("\t")
        commits.append(subject)
    generated_commits = _render_commit_categories(commits)
    diff_args = ["diff", "--name-only", "-z", base_sha, head_sha]
    try:
        raw_paths = require_success(run_git(diff_args, cwd=Path.cwd()), diff_args)
        changed = [path.decode("utf-8") for path in raw_paths.split(b"\0") if path]
    except (GitExecutionError, UnicodeDecodeError) as error:
        raise PromotionError("Could not decode changed paths from Git.") from error
    tests = [path for path in changed if path.startswith("tests/")]
    test_summary = (
        "\n".join(f"* `{path}`" for path in tests)
        if tests
        else "* No test files changed. This describes changed files, not test results."
    )
    replacements = {
        "<!-- GENERATED_COMMITS -->": generated_commits,
        "<!-- GENERATED_TESTS -->": test_summary,
    }
    for marker, value in replacements.items():
        if template.count(marker) != 1:
            raise PromotionError(
                f"Promotion template must contain exactly one {marker} marker."
            )
        template = template.replace(marker, value)
    return template


def prepare_promotion(template: str) -> str | None:
    """Preflight current refs and create or reuse a draft promotion PR."""
    existing = open_promotion()
    existing_url = _existing_promotion_url(existing)
    if existing_url:
        return existing_url

    run(["git", "fetch", "--no-tags", REMOTE, "main", "devel"])
    base_sha, head_sha = remote_refs()
    run(["git", "cat-file", "-e", f"{base_sha}^{{commit}}"])
    run(["git", "cat-file", "-e", f"{head_sha}^{{commit}}"])
    ancestry = run_git(
        ["merge-base", "--is-ancestor", base_sha, head_sha], cwd=Path.cwd()
    )
    if ancestry.returncode not in (0, 1):
        raise PromotionError("Could not check branch ancestry.")
    if ancestry.returncode == 1:
        if base_sha == head_sha:
            return None
        raise PromotionError(
            "main and devel have diverged; synchronize them through a reviewed PR before retrying."
        )
    if base_sha == head_sha:
        return None
    if run(["git", "rev-parse", f"{base_sha}^{{tree}}"]) == run(
        ["git", "rev-parse", f"{head_sha}^{{tree}}"]
    ):
        return None

    try:
        validate_revisions(base_sha, head_sha, "main", "devel")
    except ValueError as error:
        raise PromotionError(str(error)) from error
    body = render_body(template, base_sha, head_sha)
    if remote_refs() != (base_sha, head_sha):
        raise PromotionError(
            "main or devel moved during preflight; rerun the workflow."
        )
    existing = open_promotion()
    existing_url = _existing_promotion_url(existing)
    if existing_url:
        return existing_url
    try:
        api = client_from_env(allow_pull_request_creation=True)
        created = api.create_pull_request(
            base="main",
            head="devel",
            title="chore: promote devel to main",
            body=body,
            draft=True,
        )
        url = created.get("html_url")
        number = created.get("number")
        if not isinstance(number, int) or isinstance(number, bool):
            raise PromotionError(
                "GitHub returned incomplete created promotion PR details."
            )
        url = validate_pull_request_url(
            url,
            number,
            owner=api.owner,
            repo=api.repo,
            api_url=api.api_url,
        )
    except (PromotionError, GitHubApiError) as create_error:
        return _recover_create_error(create_error, base_sha, head_sha)
    inspected = inspect_promotion(url, number, api=api)
    if inspected.get("isDraft") is not True or (
        inspected.get("headSha"),
        inspected.get("baseSha"),
    ) != (head_sha, base_sha):
        raise PromotionError(
            f"Draft {url} was not created as a draft at the validated revisions. "
            "Keep it draft, close it, and rerun."
        )
    return url


def main() -> int:
    template_path = Path(
        os.environ.get(
            "PROMOTION_TEMPLATE", ".github/PULL_REQUEST_TEMPLATE/promotion.md"
        )
    )
    try:
        url = prepare_promotion(template_path.read_text(encoding="utf-8"))
    except (OSError, PromotionError, ValueError) as error:
        print(f"Promotion preflight failed: {error}", file=sys.stderr)
        return 1
    if url:
        print(f"Promotion PR: {url}")
        output = os.environ.get("GITHUB_OUTPUT")
        if output:
            with Path(output).open("a", encoding="utf-8") as stream:
                stream.write(f"pull-request-url={url}\n")
    else:
        print("No changes to promote: main and devel are identical.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
