"""Behavioral tests for the coordinated upgrade input and publication script."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/prepare_ha_upgrade.py"
MANIFESTS = {
    "requirements_test.txt",
    "requirements/ha-candidate/requirements.txt",
}
UpgradeRepo = tuple[Path, Path, dict[str, str]]


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, check=True, text=True, capture_output=True
    )
    return result.stdout.strip()


@pytest.fixture
def upgrade_repo(tmp_path: Path) -> UpgradeRepo:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "devel")
    _git(repo, "config", "user.name", "Upgrade test")
    _git(repo, "config", "user.email", "upgrade@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "requirements_test.txt").write_text("homeassistant==2026.11.3\n")
    candidate = repo / "requirements/ha-candidate/requirements.txt"
    candidate.parent.mkdir(parents=True)
    candidate.write_text("homeassistant==2026.11.3\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    real_git = subprocess.run(
        ["which", "git"], check=True, text=True, capture_output=True
    ).stdout.strip()
    git_log = tmp_path / "git.jsonl"
    (bin_dir / "git").write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"log = {str(git_log)!r}\n"
        "args = sys.argv[1:]\n"
        "with open(log, 'a', encoding='utf-8') as stream: stream.write(json.dumps(args) + '\\n')\n"
        "if args and args[0] == 'push': raise SystemExit(0)\n"
        f"os.execv({real_git!r}, [{real_git!r}, *args])\n",
        encoding="utf-8",
    )
    gh_log = tmp_path / "gh.jsonl"
    (bin_dir / "gh").write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"log = {str(gh_log)!r}\n"
        "args = sys.argv[1:]\n"
        "with open(log, 'a', encoding='utf-8') as stream: stream.write(json.dumps(args) + '\\n')\n"
        "if args[:3] == ['pr', 'list', '--repo']: print(os.environ.get('TEST_PR_LIST', '[]'))\n"
        "elif args[:2] == ['pr', 'create']: print('https://example.invalid/pr/1')\n"
        "elif args[:2] == ['pr', 'view']: print('https://example.invalid/pr/1')\n",
        encoding="utf-8",
    )
    (bin_dir / "git").chmod(0o755)
    (bin_dir / "gh").chmod(0o755)
    env = os.environ.copy()
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}",
        GITHUB_REPOSITORY="owner/repository",
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary.md"),
        TEST_GIT_LOG=str(git_log),
        TEST_GH_LOG=str(gh_log),
    )
    return repo, tmp_path, env


def _run(
    repo: Path, env: dict[str, str], *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=repo,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def _calls(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_version_input_accepts_valid_and_rejects_malformed() -> None:
    valid = subprocess.run(
        [sys.executable, str(SCRIPT), "validate-version", "2026.11.4"],
        check=False,
        capture_output=True,
    )
    invalid = subprocess.run(
        [sys.executable, str(SCRIPT), "validate-version", "latest"],
        check=False,
        capture_output=True,
    )
    assert valid.returncode == 0
    assert invalid.returncode != 0


def test_malformed_publish_input_fails_before_git_or_remote_operations(
    upgrade_repo: UpgradeRepo,
) -> None:
    repo, tmp_path, env = upgrade_repo

    result = _run(repo, env, "publish", "latest")

    assert result.returncode != 0
    assert not _calls(tmp_path / "git.jsonl")
    assert not _calls(tmp_path / "gh.jsonl")


def test_unchanged_stack_does_not_make_remote_calls(upgrade_repo: UpgradeRepo) -> None:
    repo, tmp_path, env = upgrade_repo

    result = _run(repo, env, "publish", "2026.11.3")

    assert result.returncode == 0, result.stderr
    assert not _calls(tmp_path / "gh.jsonl")
    assert not any(
        call and call[0] == "push" for call in _calls(tmp_path / "git.jsonl")
    )


def test_changed_stack_publishes_only_manifests_and_creates_devel_pr(
    upgrade_repo: UpgradeRepo,
) -> None:
    repo, tmp_path, env = upgrade_repo
    (repo / "requirements_test.txt").write_text("homeassistant==2026.11.4\n")
    (repo / "requirements/ha-candidate/requirements.txt").write_text(
        "homeassistant==2026.11.4\n"
    )
    (repo / "untracked.txt").write_text("not staged\n")

    result = _run(repo, env, "publish", "2026.11.4")

    assert result.returncode == 0, result.stderr
    committed = set(_git(repo, "show", "--format=", "--name-only", "HEAD").splitlines())
    assert committed == MANIFESTS
    calls = _calls(tmp_path / "gh.jsonl")
    create = next(call for call in calls if call[:2] == ["pr", "create"])
    assert create[create.index("--base") + 1] == "devel"
    assert [
        "push",
        "--force",
        "origin",
        "HEAD:refs/heads/automation/ha-stack-upgrade",
    ] in _calls(tmp_path / "git.jsonl")


def test_existing_devel_pr_is_updated(upgrade_repo: UpgradeRepo) -> None:
    repo, tmp_path, env = upgrade_repo
    (repo / "requirements_test.txt").write_text("homeassistant==2026.11.4\n")
    env["TEST_PR_LIST"] = '[{"number":17,"baseRefName":"devel"}]'

    result = _run(repo, env, "publish", "2026.11.4")

    assert result.returncode == 0, result.stderr
    calls = _calls(tmp_path / "gh.jsonl")
    assert any(call[:3] == ["pr", "edit", "17"] for call in calls)
    assert not any(call[:2] == ["pr", "create"] for call in calls)


def test_wrong_base_pr_fails_before_force_push(upgrade_repo: UpgradeRepo) -> None:
    repo, tmp_path, env = upgrade_repo
    (repo / "requirements_test.txt").write_text("homeassistant==2026.11.4\n")
    env["TEST_PR_LIST"] = '[{"number":17,"baseRefName":"main"}]'

    result = _run(repo, env, "publish", "2026.11.4")

    assert result.returncode != 0
    assert "does not target devel" in result.stderr
    assert not any(
        call and call[0] == "push" for call in _calls(tmp_path / "git.jsonl")
    )
    assert not any(
        call[:2] in (["pr", "edit"], ["pr", "create"])
        for call in _calls(tmp_path / "gh.jsonl")
    )
