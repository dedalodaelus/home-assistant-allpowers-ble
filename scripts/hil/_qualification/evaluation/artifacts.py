"""Scoped artifact loading used by tier evidence evaluators."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scripts.hil._qualification.context import resolve_root


def _read_artifact(path: Any, repo_root: Path | None = None) -> dict[str, Any] | None:
    if not isinstance(path, str) or not path:
        return None
    root = resolve_root(repo_root)
    try:
        resolved = (root / path).resolve()
        resolved.relative_to(root)
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except OSError, UnicodeError, ValueError, TypeError:
        return None
    return payload if isinstance(payload, dict) else None


def _scope_matches(
    artifact: dict[str, Any], run: dict[str, Any], revision: dict[str, Any]
) -> bool:
    expected = {
        "revision_id": revision.get("id"),
        "model": revision.get("model"),
        "hardware_revision": revision.get("hardware_version"),
        "firmware_version": run.get("firmware_version"),
        "route": run.get("route"),
        "run_id": run.get("run_id"),
        "session_id": run.get("session_id"),
        "build_fingerprint": run.get("build_fingerprint"),
        "captured_at": run.get("captured_at"),
    }
    return all(artifact.get(key) == value for key, value in expected.items())


def _scope_artifact(
    path: Any,
    run: dict[str, Any],
    revision: dict[str, Any],
    *,
    artifact_type: str,
    repo_root: Path | None = None,
) -> dict[str, Any] | None:
    artifact = _read_artifact(path, repo_root=repo_root)
    if (
        artifact is None
        or artifact.get("artifact_type") != artifact_type
        or not _scope_matches(artifact, run, revision)
    ):
        return None
    return artifact
