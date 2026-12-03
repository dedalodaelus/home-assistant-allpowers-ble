"""Resolve the repository root explicitly for qualification operations."""

from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parents[3]


def resolve_root(repo_root: Path | None = None) -> Path:
    """Return a canonical explicit root, defaulting to this source checkout."""
    return (DEFAULT_ROOT if repo_root is None else repo_root).resolve()
