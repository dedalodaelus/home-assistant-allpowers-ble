"""Review answers and checkout helpers shared by HIL review tests."""

from __future__ import annotations
from pathlib import Path
import subprocess
import pytest


def _commit_checkout(repo_root: Path) -> None:
    """Make test checkouts clean before exercising tracked evidence writes."""
    subprocess.run(
        ["git", "-C", str(repo_root), "config", "user.name", "Test"], check=True
    )
    subprocess.run(
        ["git", "-C", str(repo_root), "config", "user.email", "test@example.invalid"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_root), "config", "commit.gpgsign", "false"],
        check=True,
    )
    subprocess.run(["git", "-C", str(repo_root), "add", "--all"], check=True)
    subprocess.run(
        ["git", "-C", str(repo_root), "commit", "-m", "test: initialize checkout"],
        check=True,
        stdout=subprocess.DEVNULL,
    )


def _tty(monkeypatch: pytest.MonkeyPatch) -> None:
    class TTY:
        @staticmethod
        def isatty() -> bool:
            return True

    monkeypatch.setattr("sys.stdin", TTY())


def _review_answers(*, reviewer: str, inspected: bool, apply: bool) -> list[str]:
    answers = ["2", reviewer, "yes" if inspected else "no", "yes"]
    if inspected:
        for _ in range(3):
            answers.extend(("pass", "yes"))
    answers.append("APPLY REVIEW" if apply else "cancel")
    return answers


def _operator_review_answers(*, reviewer: str, apply: bool) -> list[str]:
    answers = [reviewer, "yes"]
    for _ in range(3):
        answers.extend(("pass", "yes"))
    answers.append("APPLY REVIEW" if apply else "cancel")
    return answers


def _selected_independent_review_answers(*, reviewer: str, apply: bool) -> list[str]:
    answers = [reviewer, "yes", "yes"]
    for _ in range(3):
        answers.extend(("pass", "yes"))
    answers.append("APPLY REVIEW" if apply else "cancel")
    return answers


def _onboard_review_answers(tier: str, *, reviewer: str) -> list[str]:
    count = {"silver": 24, "gold": 36}[tier]
    return [
        "yes",
        "APPLY IMPORT",
        "2",
        "REVIEWER READY",
        *_selected_independent_review_answers(reviewer="Bronze reviewer", apply=True),
        reviewer,
        "yes",
        *("yes" for _ in range(count - 1)),
        "APPLY REVIEW",
    ]
