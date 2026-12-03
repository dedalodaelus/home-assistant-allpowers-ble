"""Orchestrate the behavior-preserving private-to-public HIL projection."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .api import HAAPIError
from .evidence_projection_bronze import _project_bronze_read_only
from .evidence_projection_bronze_binding import _bind_bronze_protocol_evidence
from .evidence_projection_guided import _project_guided_tier_execution
from .evidence_projection_privacy import _safe_versioned
from .evidence_projection_scenario import (
    _load_private_scenario_checkpoint,
    _project_scenario_records,
)
from .evidence_projection_sources import _read_json, _safe_directory
from .evidence_projection_traces import _project_private_traces


def build_public(run_path: Path) -> tuple[Path, dict[str, bytes], dict[str, Any]]:
    """Project a legacy flat or private/ run without modifying source files."""
    run_path = run_path.expanduser()
    if run_path.name == "private" and run_path.is_dir():
        private = run_path
        run_dir = run_path.parent
    elif (run_path / "private").is_dir():
        run_dir, private = run_path, run_path / "private"
    else:
        run_dir = run_path
        private = run_path
    _safe_directory(run_dir)
    _safe_directory(private)
    missing_sources = []
    source_files = {}
    for filename in ("environment.json", "session.json"):
        try:
            source_files[filename] = _read_json(private / filename)
        except FileNotFoundError:
            missing_sources.append(filename)
            source_files[filename] = {"schema_version": 1}
    env = source_files["environment.json"]
    session = source_files["session.json"]
    if (
        type(env.get("schema_version")) is not int
        or env.get("schema_version") != 1
        or type(session.get("schema_version")) is not int
        or session.get("schema_version") != 1
    ):
        raise HAAPIError("Unsupported private HIL source schema")
    raw_run_id = session.get("run_id")
    if raw_run_id is not None and (
        not isinstance(raw_run_id, str)
        or re.fullmatch(r"[a-f0-9]{16}", raw_run_id) is None
    ):
        raise HAAPIError("Invalid private HIL run identity")
    scenario_checkpoint = _load_private_scenario_checkpoint(private, raw_run_id)
    public_session = _safe_versioned(session, "session.json")
    if isinstance(raw_run_id, str):
        public_session["data"]["run_id"] = hashlib.sha256(
            ("allpowers-hil-public-run:" + raw_run_id).encode("utf-8")
        ).hexdigest()[:16]
    files: dict[str, bytes] = {
        "environment.json": (
            json.dumps(
                _safe_versioned(env, "environment.json"), sort_keys=True, indent=2
            )
            + "\n"
        ).encode(),
        "session.json": (
            json.dumps(public_session, sort_keys=True, indent=2) + "\n"
        ).encode(),
    }
    files.update(_project_guided_tier_execution(private, run_dir, raw_run_id))
    files.update(_project_bronze_read_only(private, raw_run_id))
    trace_files, omissions, capture_stats, trace_references = _project_private_traces(
        private, raw_run_id, missing_sources, scenario_checkpoint
    )
    files.update(trace_files)
    capture_index = len(capture_stats)
    scenario_bytes = _project_scenario_records(scenario_checkpoint, trace_references)
    if scenario_bytes is not None:
        files["scenarios.json"] = scenario_bytes
    bronze_bytes = _bind_bronze_protocol_evidence(files, trace_references)
    if bronze_bytes is not None:
        files["tier-bronze-read-only.json"] = bronze_bytes
    public_dir = run_dir / "public"
    safe_run_id = json.loads(files["session.json"]).get("data", {}).get("run_id")
    return (
        run_dir,
        files,
        {
            "omissions": sorted(set(omissions)),
            "capture_count": capture_index,
            "capture_stats": capture_stats,
            "public_dir": public_dir,
            "run_id": safe_run_id if isinstance(safe_run_id, str) else "unavailable",
        },
    )
