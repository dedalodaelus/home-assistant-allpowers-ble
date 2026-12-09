"""Behavioral regression checks for the isolated pre-commit quality lane."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_QUALITY_LANE = Path("scripts/ci_quality_lane.py").resolve()


def _git(repository: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _repository(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "--quiet")
    _git(path, "config", "user.name", "CI quality lane test")
    _git(path, "config", "user.email", "ci-quality-lane@example.invalid")
    (path / "tracked.txt").write_text("original\n", encoding="utf-8")
    _git(path, "add", "tracked.txt")
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "init"],
        cwd=path,
        check=True,
    )
    return path


def _stub_tools(path: Path) -> Path:
    path.mkdir()
    pre_commit = path / "pre-commit"
    pre_commit.write_text(
        "#!/usr/bin/env python3\n"
        "import os\n"
        "from pathlib import Path\n"
        "with Path(os.environ['QUALITY_LANE_LOG']).open('a') as log:\n"
        "    log.write(f'pre-commit|{Path.cwd()}\\n')\n"
        "mode = os.environ.get('PRECOMMIT_MODE', 'clean')\n"
        "if mode.startswith('tracked'):\n"
        "    Path('tracked.txt').write_text('modified\\n')\n"
        "elif mode == 'untracked':\n"
        "    Path('created.txt').write_text('created\\n')\n"
        "raise SystemExit(int(os.environ.get('PRECOMMIT_EXIT', '0')))\n",
        encoding="utf-8",
    )
    pre_commit.chmod(0o755)
    ruff = path / "ruff"
    ruff.write_text(
        "#!/usr/bin/env python3\n"
        "import os\n"
        "import sys\n"
        "from pathlib import Path\n"
        "command = ' '.join(sys.argv[1:])\n"
        "with Path(os.environ['QUALITY_LANE_LOG']).open('a') as log:\n"
        "    log.write(f'ruff:{command}|{Path.cwd()}\\n')\n",
        encoding="utf-8",
    )
    ruff.chmod(0o755)
    return path


def _run_lane(
    repository: Path, binary_dir: Path, worktree: Path, log: Path, **options: Any
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment.update(
        PATH=f"{binary_dir}{os.pathsep}{environment['PATH']}",
        QUALITY_LANE_LOG=str(log),
        **options,
    )
    return subprocess.run(
        [
            sys.executable,
            str(_QUALITY_LANE),
            "--revision",
            "HEAD",
            "--worktree",
            str(worktree),
        ],
        cwd=repository,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )


def _assert_worktree_removed(repository: Path, temporary: Path) -> None:
    assert not temporary.exists()
    worktrees = _git(repository, "worktree", "list", "--porcelain")
    assert worktrees.count("worktree ") == 1


def test_clean_hooks_run_both_ruff_commands_on_original_checkout(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path / "repository")
    binary_dir = _stub_tools(tmp_path / "bin")
    worktree = tmp_path / "pre-commit-worktree"
    log = tmp_path / "commands.log"

    result = _run_lane(repository, binary_dir, worktree, log)

    assert result.returncode == 0, result.stderr
    commands = log.read_text(encoding="utf-8").splitlines()
    assert commands[0] == f"pre-commit|{worktree}"
    assert commands[1:] == [
        f"ruff:format --check custom_components scripts tests|{repository}",
        f"ruff:check custom_components scripts tests|{repository}",
    ]
    assert (repository / "tracked.txt").read_text(encoding="utf-8") == "original\n"
    _assert_worktree_removed(repository, worktree)


@pytest.mark.parametrize(
    ("mode", "exit_code"),
    [("tracked", "7"), ("tracked", "0"), ("untracked", "0")],
)
def test_mutating_or_failing_hooks_fail_without_touching_checkout_or_running_ruff(
    tmp_path: Path,
    mode: str,
    exit_code: str,
) -> None:
    repository = _repository(tmp_path / "repository")
    binary_dir = _stub_tools(tmp_path / "bin")
    worktree = tmp_path / "pre-commit-worktree"
    log = tmp_path / "commands.log"

    result = _run_lane(
        repository,
        binary_dir,
        worktree,
        log,
        PRECOMMIT_MODE=mode,
        PRECOMMIT_EXIT=exit_code,
    )

    assert result.returncode != 0
    assert log.read_text(encoding="utf-8").splitlines() == [f"pre-commit|{worktree}"]
    assert (repository / "tracked.txt").read_text(encoding="utf-8") == "original\n"
    assert not (repository / "created.txt").exists()
    _assert_worktree_removed(repository, worktree)
