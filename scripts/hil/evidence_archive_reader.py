"""Standalone validation of untrusted public HIL ZIP archives."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .api import HAAPIError
from .evidence_archive_io import _read_public_archive
from .evidence_schema import _load_public_json
from .evidence_verify_cross_evidence import _validate_cross_evidence
from .evidence_verify_manifest import _validate_archive_manifest
from .evidence_verify_members import _validate_public_json_member
from .evidence_verify_report import _validate_public_report
from .evidence_verify_trace_rows import _validate_public_jsonl


def verify_public_archive(
    path: Path, *, include_contents: bool = False
) -> dict[str, Any] | tuple[dict[str, Any], dict[str, bytes], str]:
    """Validate a public archive without invoking private-data projections."""
    data, archive_digest = _read_public_archive(path)
    manifest, captures, listed = _validate_archive_manifest(data)
    for name, item in listed.items():
        if (
            item.get("size") != len(data[name])
            or item.get("sha256") != hashlib.sha256(data[name]).hexdigest()
        ):
            raise HAAPIError("HIL archive digest mismatch")
        if name.endswith(".json"):
            _validate_public_json_member(name, data[name], data, captures)
        elif name.endswith(".jsonl"):
            _validate_public_jsonl(name, data[name])
    event_rows = [
        _load_public_json(line) for line in data.get("events.jsonl", b"").splitlines()
    ]
    frame_rows = [
        _load_public_json(line) for line in data.get("frames.jsonl", b"").splitlines()
    ]
    _validate_cross_evidence(data, captures, event_rows, frame_rows)
    _validate_public_report(data, manifest, captures)
    if include_contents:
        return manifest, data, archive_digest
    return manifest
