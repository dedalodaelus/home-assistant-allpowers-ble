from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

from scripts.hil._qualification.context import resolve_root
from scripts.hil._qualification.schema import MAC_ADDRESS, _error


def _capture_rows(
    values: Any, *, repo_root: Path | None = None
) -> list[dict[str, Any]] | None:
    """Load scoped JSONL rows, returning None if any capture is malformed."""
    root = resolve_root(repo_root)
    if not isinstance(values, list):
        return []
    rows: list[dict[str, Any]] = []
    for value in values:
        if (
            not isinstance(value, str)
            or not value.endswith(".jsonl")
            or ".sample." in Path(value).name
        ):
            continue
        path = (root / value).resolve()
        try:
            path.relative_to(root)
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError, UnicodeError, ValueError:
            return None
        for line in lines:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError, TypeError:
                return None
            if not isinstance(row, dict):
                return None
            rows.append(row)
    return rows


def _evidence_digests(
    references: Any, *, repo_root: Path | None = None
) -> dict[str, str] | None:
    """Return a stable path-to-SHA256 manifest for every referenced file."""
    root = resolve_root(repo_root)
    if not isinstance(references, list) or not references:
        return None
    digests: dict[str, str] = {}
    for value in references:
        if not isinstance(value, str) or not value:
            return None
        path = (root / value).resolve()
        try:
            path.relative_to(root)
            digests[value] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError, ValueError:
            return None
    return dict(sorted(digests.items()))


def _archive_backed_run(run: Any) -> bool:
    """Identify imported public archives independently of optional digest fields."""
    if not isinstance(run, dict):
        return False
    run_id = run.get("run_id")
    if isinstance(run_id, str) and run_id.startswith("archive-"):
        return True
    if any(key in run for key in ("archive_sha256", "content_sha256", "source_run_id")):
        return True
    evidence = run.get("evidence")
    return isinstance(evidence, list) and any(
        isinstance(value, str)
        and Path(value).name in {"manifest.json", "tier-artifacts.json"}
        for value in evidence
    )


def _valid_archive_provenance(
    run: dict[str, Any],
    *,
    revision_id: str,
    revision_model: str,
    hardware_revision: str,
    firmware_version: Any,
    route: Any,
    repo_root: Path | None = None,
) -> bool:
    """Rebuild the imported content identity from its retained public members."""
    archive_sha = run.get("archive_sha256")
    content_sha = run.get("content_sha256")
    if (
        not isinstance(archive_sha, str)
        or re.fullmatch(r"[a-f0-9]{64}", archive_sha) is None
        or not isinstance(content_sha, str)
        or re.fullmatch(r"[a-f0-9]{64}", content_sha) is None
        or "source_run_id" not in run
    ):
        return False
    source_run_id = run.get("source_run_id")
    if source_run_id is not None and (
        not isinstance(source_run_id, str) or not source_run_id
    ):
        return False

    root = resolve_root(repo_root)
    try:
        from scripts.hil.evidence import PUBLIC_NAMES
        from scripts.hil.importer import (
            _canonical_content_sha256,
            _canonical_model,
            _logical_run_id,
        )

        members: dict[str, bytes] = {}
        for value in run.get("evidence", []):
            if not isinstance(value, str) or Path(value).name not in PUBLIC_NAMES:
                continue
            name = Path(value).name
            if name in members:
                return False
            path = (root / value).resolve()
            path.relative_to(root)
            members[name] = path.read_bytes()
        if "manifest.json" not in members or "session.json" not in members:
            return False
        rebuilt_content_sha = _canonical_content_sha256(members)
        if rebuilt_content_sha != content_sha:
            return False
        model = _canonical_model(revision_model)
        if model in {None, "unknown"}:
            model = None
        hardware: str | None = hardware_revision
        if hardware == "unknown":
            hardware = None
        scope = {
            "revision_id": revision_id,
            "model": model,
            "hardware_version": hardware,
            "firmware_version": firmware_version,
            "route": route,
        }
        expected_run_id = _logical_run_id(
            source_run_id=source_run_id,
            content_sha256=content_sha,
            scope=scope,
        )
        return run.get("run_id") == expected_run_id
    except OSError, ValueError, TypeError, KeyError:
        return False


def _check_evidence(
    values: Any,
    context: str,
    errors: list[str],
    *,
    required: bool = False,
    repo_root: Path | None = None,
) -> None:
    root = resolve_root(repo_root)
    if not isinstance(values, list) or (required and not values):
        _error(
            errors,
            f"{context} evidence must be {'a non-empty' if required else 'a'} list",
        )
        return
    for index, value in enumerate(values, 1):
        if (
            not isinstance(value, str)
            or not value
            or "\\" in value
            or Path(value).is_absolute()
            or ".." in Path(value).parts
        ):
            _error(
                errors,
                f"{context} evidence[{index}] must be a safe repository-relative path",
            )
            continue
        path = (root / value).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            _error(errors, f"{context} evidence[{index}] escapes the repository")
            continue
        if not path.is_file():
            _error(errors, f"{context} evidence file not found: {value}")
            continue
        try:
            contents = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            _error(errors, f"{context} evidence file unreadable {value}: {exc}")
            continue
        if MAC_ADDRESS.search(contents):
            _error(errors, f"{value} contains a Bluetooth MAC address")
