"""Source inventory and revision helpers for the quality audit."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import subprocess

SOURCE_ROOTS = (
    "custom_components/allpowers_ble",
    "scripts",
    "tests",
)
IGNORED_DIRECTORIES = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    ".venv-hil",
    "__pycache__",
    "build",
    "dist",
    "env",
    "venv",
}
COMMIT = re.compile(r"^[0-9a-f]{40,64}$", re.IGNORECASE)


def source_files(root: Path) -> list[Path]:
    """List owned Python sources, excluding generated and virtualenv trees."""
    files: list[Path] = []
    for relative_root in SOURCE_ROOTS:
        source_root = root / relative_root
        if not source_root.is_dir():
            raise ValueError(f"missing audit source root: {relative_root}")
        for current, directories, names in os.walk(source_root, followlinks=False):
            directories[:] = sorted(
                name
                for name in directories
                if name not in IGNORED_DIRECTORIES
                and not name.startswith((".pytest-tmp-", ".pytest_cache-"))
                and not (Path(current) / name).is_symlink()
            )
            for name in sorted(names):
                path = Path(current) / name
                if name.endswith(".py") and not path.is_symlink() and path.is_file():
                    files.append(path.relative_to(root))
    if not files:
        raise ValueError("no owned Python source files were found")
    return sorted(files)


def resolve_commit(root: Path, ref: str) -> str:
    """Resolve a local Git ref to an immutable commit SHA."""
    if not ref or ref.startswith("-") or "\x00" in ref:
        raise ValueError("revision must be a non-empty Git ref")
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", f"{ref}^{{commit}}"],
        check=False,
        capture_output=True,
        text=True,
    )
    commit = result.stdout.strip()
    if result.returncode or not COMMIT.fullmatch(commit):
        raise ValueError(f"revision does not resolve to a commit: {ref!r}")
    return commit


def resolve_tree(root: Path, ref: str) -> str:
    """Resolve a revision's immutable Git tree ID."""
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", f"{ref}^{{tree}}"],
        check=False,
        capture_output=True,
        text=True,
    )
    tree = result.stdout.strip()
    if result.returncode or not COMMIT.fullmatch(tree):
        raise ValueError(f"revision does not resolve to a tree: {ref!r}")
    return tree


def source_inventory_sha256(root: Path) -> str:
    """Hash the exact ordered owned-source inventory and its file contents."""
    digest = hashlib.sha256()
    for relative in source_files(root):
        digest.update(relative.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update((root / relative).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def worktree_is_clean(root: Path) -> bool:
    """Report whether the checked-out revision has any tracked/untracked edits."""
    result = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(
            f"cannot inspect source worktree state: {result.stderr.strip()}"
        )
    return not result.stdout.strip()


def require_clean_worktree(root: Path, label: str) -> None:
    """Reject source edits that cannot be represented by the resolved Git SHA."""
    if not worktree_is_clean(root):
        raise ValueError(
            f"{label} worktree is dirty; commit or remove tracked and untracked "
            "changes before SHA-based auditing"
        )
    sources = source_files(root)
    tracked = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "--literal-pathspecs",
            "ls-files",
            "--error-unmatch",
            "--",
            *(source.as_posix() for source in sources),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if tracked.returncode:
        raise ValueError(
            f"{label} source tree contains Python files not tracked by its Git revision"
        )


def create_baseline_worktree(root: Path, ref: str, target: Path) -> str:
    """Create a detached temporary worktree for an exact comparison revision."""
    commit = resolve_commit(root, ref)
    result = subprocess.run(
        ["git", "-C", str(root), "worktree", "add", "--detach", str(target), commit],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(f"cannot prepare baseline worktree: {result.stderr.strip()}")
    return commit


def remove_baseline_worktree(root: Path, target: Path) -> None:
    """Remove a worktree created by this audit run."""
    result = subprocess.run(
        ["git", "-C", str(root), "worktree", "remove", "--force", str(target)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(f"cannot remove baseline worktree: {result.stderr.strip()}")
