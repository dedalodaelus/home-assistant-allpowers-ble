"""Shell-safe command rendering for HIL and PR handoff output."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts._shared.git import GitExecutionError
from scripts.hil import cli


@pytest.fixture(autouse=True)
def configure_event_loop() -> Generator[None, None, None]:
    """Pure shell-rendering tests do not need Home Assistant event-loop setup."""
    yield


def test_posix_shell_arguments_are_quoted_without_expansion() -> None:
    assert (
        cli._shell_quote("space and 'quote", powershell=False)
        == "'space and '\"'\"'quote'"
    )
    assert cli._shell_join(["git", "add", "file with spaces"], powershell=False) == (
        "git add 'file with spaces'"
    )


def test_powershell_arguments_escape_single_quotes() -> None:
    assert cli._shell_quote("C:\\work dir\\it's safe", powershell=True) == (
        "'C:\\work dir\\it''s safe'"
    )
    assert cli._shell_join(["gh", "pr create", "a&b"], powershell=True) == (
        "'gh' 'pr create' 'a&b'"
    )


def test_current_feature_branch_requires_clean_nonprotected_checkout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    outputs = iter(("feat/issue-330\n", ""))
    monkeypatch.setattr(
        cli,
        "run_git_process",
        lambda *_args, **_kwargs: SimpleNamespace(stdout=next(outputs)),
    )

    assert cli._current_feature_branch(tmp_path) == "feat/issue-330"


@pytest.mark.parametrize(
    ("branch", "status", "expected"),
    [("devel", "", None), ("main", "", None), ("feature", " M file.py", None)],
)
def test_current_feature_branch_rejects_protected_or_dirty_checkout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    branch: str,
    status: str,
    expected: str | None,
) -> None:
    outputs = iter((branch, status))
    monkeypatch.setattr(
        cli,
        "run_git_process",
        lambda *_args, **_kwargs: SimpleNamespace(stdout=next(outputs)),
    )

    assert cli._current_feature_branch(tmp_path) is expected


def test_current_feature_branch_fails_closed_on_git_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        cli,
        "run_git_process",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            GitExecutionError(["status"], "timed out after 3 seconds")
        ),
    )

    assert cli._current_feature_branch(tmp_path) is None
