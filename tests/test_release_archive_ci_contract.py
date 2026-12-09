"""Ensure the installed archive smoke gates CI candidate upload."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def test_release_smoke_uses_candidate_and_precedes_candidate_upload() -> None:
    workflow = yaml.safe_load(
        Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    jobs = workflow["jobs"]
    quality = jobs["quality_aggregate"]
    release = jobs["release_validation"]
    steps: list[dict[str, Any]] = release["steps"]
    assert "release_validation" in quality["needs"]
    assert release["needs"] == ["quality_checks", "unit_tests", "real_ha_tests"]
    names = [step.get("name") for step in steps]
    smoke_index = names.index(
        "Smoke test installed release archive with real Home Assistant"
    )
    upload_index = names.index("Upload release candidate")
    smoke = steps[smoke_index]

    assert smoke_index > names.index("Release metadata dry-run (non-publishing)")
    assert smoke_index < upload_index
    assert "scripts/smoke_release_archive.py" in smoke["run"]
    assert "--archive dist/allpowers_ble.zip" in smoke["run"]
    assert "--checksum dist/allpowers_ble.zip.sha256" in smoke["run"]
    assert smoke.get("env", {}).get("PYTHONDONTWRITEBYTECODE") == "1"
