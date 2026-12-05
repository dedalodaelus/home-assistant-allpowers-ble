"""Atomic report and archive writing for public HIL evidence."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
from typing import Any
import zipfile

from ..api import HAAPIError
from ..interaction import present
from .archive_reader import verify_public_archive
from .projection.builder import build_public
from .projection.sources import _regular
from .report import _render_report
from .schema.common import PUBLIC_SCHEMA, _load_public_json


def write_report(run_path: Path) -> Path:
    _, files, meta = build_public(run_path)
    for name, content in files.items():
        _atomic_write(meta["public_dir"] / name, content)
    scenarios = (
        json.loads(files["scenarios.json"])
        if "scenarios.json" in files
        else {"steps": []}
    )
    environment = json.loads(files["environment.json"])
    session = json.loads(files["session.json"])
    event_count = len(files.get("events.jsonl", b"").splitlines())
    routes = {row["route"] for row in meta["capture_stats"]}
    route_summary = (
        next(iter(routes)) if len(routes) == 1 else "mixed" if routes else "unverified"
    )
    report = _render_report(
        meta["run_id"],
        environment,
        session,
        scenarios,
        event_count,
        meta["capture_count"],
        route_summary,
        _load_public_json(files["tier-execution.json"])
        if "tier-execution.json" in files
        else None,
        _load_public_json(files["tier-artifacts.json"])
        if "tier-artifacts.json" in files
        else None,
        _load_public_json(files["tier-bronze-read-only.json"])
        if "tier-bronze-read-only.json" in files
        else None,
        meta["capture_stats"],
    )
    _atomic_write(meta["public_dir"] / "report.md", report)
    all_files = {**files, "report.md": report}
    manifest = _write_manifest(meta["public_dir"], all_files, meta, exported=False)
    _atomic_write(
        meta["public_dir"] / "manifest.json",
        (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode(),
    )
    return meta["public_dir"] / "report.md"


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (
        path.parent.is_symlink()
        or not path.parent.is_dir()
        or stat.S_IMODE(path.parent.stat().st_mode) & 0o077
        or path.is_symlink()
    ):
        raise HAAPIError("Unsafe HIL public output path")
    temp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(
        temp,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    except Exception:
        temp.unlink(missing_ok=True)
        raise


def _write_manifest(
    public_dir: Path, files: dict[str, bytes], meta: dict[str, Any], *, exported: bool
) -> dict[str, Any]:
    environment = json.loads(files["environment.json"])
    integration = environment.get("data", {}).get("integration", {})

    def fact_value(name: str) -> str | None:
        fact = integration.get(name)
        value = fact.get("value") if isinstance(fact, dict) else None
        return value if isinstance(value, str) else None

    manifest = {
        "schema_version": PUBLIC_SCHEMA,
        "run_id": meta["run_id"],
        "toolkit_version": "unversioned",
        "toolkit_schema_version": PUBLIC_SCHEMA,
        "build_provenance": {
            "installed_manifest_version": fact_value("installed_manifest_version"),
            "verification": fact_value("build_match") or "unverified",
            "runner_checkout_commit": fact_value("runner_checkout_commit"),
            "installed_commit": fact_value("installed_commit"),
            "installed_fingerprint": fact_value("installed_fingerprint"),
            "checkout_fingerprint": fact_value("checkout_fingerprint"),
            "verification_reason": fact_value("verification_reason"),
        },
        "privacy_policy": "allowlist",
        "validation": "passed",
        "export_confirmed": exported,
        "qualification_status": "inconclusive",
        "omissions": meta["omissions"],
        "captures": {
            "count": meta["capture_count"],
            "events": sum(1 for _ in files.get("events.jsonl", b"").splitlines()),
            "frames": sum(row["frames"] for row in meta["capture_stats"]),
            "dropped_events": sum(
                row["dropped_events"] for row in meta["capture_stats"]
            ),
            "dropped_frames": sum(
                row["dropped_frames"] for row in meta["capture_stats"]
            ),
            "complete": bool(meta["capture_stats"])
            and all(row["complete"] for row in meta["capture_stats"]),
            "by_capture": meta["capture_stats"],
        },
        "files": [
            {"name": n, "size": len(b), "sha256": hashlib.sha256(b).hexdigest()}
            for n, b in sorted(files.items())
        ],
    }
    return manifest


def export_archive(run_path: Path, *, confirmed: bool) -> Path:
    run_dir, files, meta = build_public(run_path)
    public_dir = meta["public_dir"]
    for name, content in files.items():
        _atomic_write(public_dir / name, content)
    report = write_report(run_dir)
    all_files = {**files, "report.md": _regular(report)}
    manifest = _write_manifest(public_dir, all_files, meta, exported=confirmed)
    manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    _atomic_write(public_dir / "manifest.json", manifest_bytes)
    preview = {
        "archive": "hil-evidence.zip",
        "files": sorted([*all_files, "manifest.json"]),
        "file_sizes": {
            name: len(content) for name, content in sorted(all_files.items())
        },
        "captures": meta["capture_stats"],
        "scenario_results": (
            json.loads(files["scenarios.json"])["steps"]
            if "scenarios.json" in files
            else []
        ),
        "omissions": meta["omissions"],
        "limitations": [
            "Frame payloads are omitted.",
            "No step is linked to a capture without verified correlation.",
            "This archive does not confer physical HIL qualification.",
        ],
        "qualification_status": "inconclusive",
    }
    present(json.dumps(preview, sort_keys=True))
    if not confirmed:
        raise HAAPIError("Export requires explicit confirmation")
    temp = run_dir / f".hil-evidence.zip.{secrets.token_hex(8)}.tmp"
    target = run_dir / "hil-evidence.zip"
    created = False
    try:
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        created = True
        os.close(fd)
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name in sorted(all_files):
                archive.writestr("public/" + name, all_files[name])
            archive.writestr("public/manifest.json", manifest_bytes)
        verify_public_archive(temp)
        with temp.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temp, target)
    except BaseException:
        if created:
            temp.unlink(missing_ok=True)
        raise
    return target
