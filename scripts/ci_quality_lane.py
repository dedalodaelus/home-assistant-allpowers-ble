"""Run pre-commit in isolation before read-only Ruff checks."""

from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path
from collections.abc import Sequence


def _run(
    command: Sequence[str],
    *,
    cwd: Path,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        check=False,
        cwd=cwd,
        capture_output=capture_output,
        text=True,
    )


def _remove_worktree(repository: Path, worktree: Path) -> bool:
    """Remove a temporary worktree and prune its git registration if needed."""
    result = _run(
        ["git", "worktree", "remove", "--force", str(worktree)], cwd=repository
    )
    if result.returncode == 0:
        return True
    shutil.rmtree(worktree, ignore_errors=True)
    prune = _run(["git", "worktree", "prune"], cwd=repository)
    return prune.returncode == 0 and not worktree.exists()


def run_quality_lane(revision: str, worktree: Path) -> int:
    """Check hooks in a detached worktree, then run Ruff on the clean checkout."""
    repository = Path.cwd().resolve()
    temporary_worktree = worktree.resolve()
    if temporary_worktree.exists():
        print(f"Pre-commit worktree path already exists: {temporary_worktree}")
        return 2

    add = _run(
        [
            "git",
            "worktree",
            "add",
            "--quiet",
            "--detach",
            str(temporary_worktree),
            revision,
        ],
        cwd=repository,
    )
    if add.returncode:
        return add.returncode

    failure = 0
    try:
        hooks = _run(["pre-commit", "run", "--all-files"], cwd=temporary_worktree)
        if hooks.returncode:
            failure = hooks.returncode
        else:
            status = _run(
                ["git", "status", "--porcelain", "--untracked-files=all"],
                cwd=temporary_worktree,
                capture_output=True,
            )
            if status.returncode:
                failure = status.returncode
            elif status.stdout:
                print(status.stdout, end="")
                print("Pre-commit hooks changed files; fix them before pushing.")
                failure = 1
    finally:
        if not _remove_worktree(repository, temporary_worktree):
            print(f"Could not clean up pre-commit worktree: {temporary_worktree}")
            failure = failure or 1

    if failure:
        return failure

    commands = (
        ["ruff", "format", "--check", "custom_components", "scripts", "tests"],
        ["ruff", "check", "custom_components", "scripts", "tests"],
    )
    for command in commands:
        result = _run(command, cwd=repository)
        if result.returncode:
            return result.returncode
    return 0


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the quality lane using the checked-out revision and temp path."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--worktree", required=True, type=Path)
    options = parser.parse_args(arguments)
    return run_quality_lane(options.revision, options.worktree)


if __name__ == "__main__":
    raise SystemExit(main())
