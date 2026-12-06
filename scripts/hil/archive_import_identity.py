"""Identity and integrity helpers for public HIL archive imports."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

from .api import HAAPIError
from .discovery import safe_model
from .evidence import verify_public_archive


def _json_file(content: bytes, name: str) -> dict[str, Any]:
    try:
        value = json.loads(content)
    except (UnicodeError, ValueError) as exc:
        raise HAAPIError(f"Invalid {name} in verified archive") from exc
    if not isinstance(value, dict):
        raise HAAPIError(f"Invalid {name} in verified archive")
    return value


def _verified_fact(device: Any, key: str) -> str | None:
    record = device.get(key) if isinstance(device, dict) else None
    if not isinstance(record, dict) or record.get("verified") is not True:
        return None
    value = record.get("value")
    return value if isinstance(value, str) and value else None


def _canonical_model(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.removeprefix("ALLPOWERS ")
    return candidate if safe_model(candidate) == candidate else None


def _route_and_completeness(manifest: dict[str, Any]) -> tuple[str, str]:
    captures = manifest["captures"]
    by_capture = captures["by_capture"]
    routes = {item["route"] for item in by_capture}
    route = (
        next(iter(routes)) if len(routes) == 1 else "mixed" if routes else "unverified"
    )
    if not by_capture:
        completeness = "unknown"
    else:
        completeness = "complete" if captures["complete"] else "incomplete"
    return route, completeness


def _revision_id(model: str | None, hardware: str | None, fallback_digest: str) -> str:
    if model is None or hardware is None:
        return f"unattributed-{fallback_digest[:12]}"
    model_part = re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-")[:40]
    hardware_part = re.sub(r"[^a-z0-9]+", "-", hardware.lower()).strip("-")[:24]
    return f"{model_part or 'model'}-hw-{hardware_part or 'unknown'}"


def _canonical_content_sha256(members: dict[str, bytes]) -> str:
    """Hash verified member names and contents, excluding ZIP container metadata."""
    canonical_members = [
        {
            "name": name,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        for name, content in sorted(members.items())
    ]
    encoded = json.dumps(
        canonical_members, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _logical_run_id(
    *,
    source_run_id: str | None,
    content_sha256: str,
    scope: dict[str, Any],
) -> str:
    identity = (
        {"source_run_id": source_run_id, "scope": scope}
        if source_run_id is not None
        else {"content_sha256": content_sha256, "scope": scope}
    )
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return f"archive-{hashlib.sha256(encoded).hexdigest()}"


def _load_archive(archive_path: Path) -> tuple[dict[str, Any], dict[str, bytes], str]:
    result = verify_public_archive(archive_path, include_contents=True)
    if not isinstance(result, tuple) or len(result) != 3:
        raise HAAPIError("Verified archive contents are unavailable")
    manifest, members, digest = result
    return manifest, members, digest
