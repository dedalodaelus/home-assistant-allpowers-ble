"""Exact-scope tier summaries used by import and review handoffs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..tiers import evaluate_tiers


def _isolated_run_tier(
    matrix: dict[str, Any],
    *,
    revision_id: str,
    run_id: str,
    firmware: str,
    route: str,
    repo_root: Path | None = None,
) -> str:
    """Evaluate one reviewed run without letting older scope evidence fill gaps."""
    item = _isolated_run_summary(
        matrix,
        revision_id=revision_id,
        run_id=run_id,
        firmware=firmware,
        route=route,
        repo_root=repo_root,
    )
    return item.get("tier", "unqualified") if item is not None else "unqualified"


def _isolated_run_summary(
    matrix: dict[str, Any],
    *,
    revision_id: str,
    run_id: str,
    firmware: str,
    route: str,
    repo_root: Path | None = None,
) -> dict[str, Any] | None:
    """Return the evaluated exact scope with every other run removed."""
    isolated = json.loads(json.dumps(matrix))
    for revision in isolated.get("revisions", []):
        if isinstance(revision, dict):
            revision["runs"] = [
                item
                for item in revision.get("runs", [])
                if isinstance(item, dict) and item.get("run_id") == run_id
            ]
    result = evaluate_tiers(isolated, repo_root=repo_root)
    return next(
        (
            item
            for item in result.get("tiers", [])
            if item.get("scope", {}).get("revision_id") == revision_id
            and item.get("scope", {}).get("firmware") == firmware
            and item.get("scope", {}).get("observed_route") == route
        ),
        None,
    )
