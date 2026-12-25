"""Named isolated helper tasks used by the local validation runner."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def record_unit_coverage_metadata(
    coverage_file: str | None, *, root: Path = ROOT
) -> int:
    """Record validated coverage metadata after a local unit shard succeeds."""
    if coverage_file is None:
        print("unit shard is missing its COVERAGE_FILE declaration", file=sys.stderr)
        return 1
    from scripts.repository.ci.ci_job_aggregate import (
        CoverageAggregationError,
        write_coverage_metadata,
    )

    shard = coverage_file.rsplit(".", 1)[-1]
    metadata_file = root / f".coverage-metadata.{shard}.json"
    try:
        write_coverage_metadata(
            root / coverage_file,
            metadata_file,
            config_file=root / "pyproject.toml",
        )
    except (CoverageAggregationError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"Coverage shard metadata written to {metadata_file}.", flush=True)
    return 0


def run_internal(mode: str, *, root: Path = ROOT) -> int:
    """Run small CI-compatible tasks invoked by named checks."""
    if mode == "--clean":
        result = subprocess.run(("make", "clean"), cwd=root, check=False)
        if result.returncode:
            return result.returncode
        return subprocess.run(
            ("python", "scripts/validate_repository.py", "--clean-tree"),
            cwd=root,
            check=False,
        ).returncode
    if mode == "--release-metadata":
        import json

        version = json.loads(
            (root / "custom_components/allpowers_ble/manifest.json").read_text(
                encoding="utf-8"
            )
        )["version"]
        return subprocess.run(
            (
                "python",
                "scripts/validate_release_metadata.py",
                "--tag",
                version,
                "--zip-path",
                "dist/allpowers_ble.zip",
                "--checksum-path",
                "dist/allpowers_ble.zip.sha256",
                "--write-checksum",
                "--verify-checksum",
            ),
            cwd=root,
            check=False,
        ).returncode
    if mode == "--hil-cli-smoke":
        import tempfile

        with tempfile.TemporaryDirectory(prefix="hil-cli-smoke-") as temporary:
            venv = Path(temporary) / "venv"
            commands = (
                ("uv", "venv", "--python", sys.executable, str(venv)),
                (
                    "uv",
                    "pip",
                    "install",
                    "--python",
                    str(venv / "bin/python"),
                    "-r",
                    "requirements_hil.txt",
                ),
                (str(venv / "bin/python"), "-m", "scripts.hil", "--help"),
                (str(venv / "bin/python"), "-m", "scripts.hil", "doctor", "--help"),
                (str(venv / "bin/python"), "-m", "scripts.hil", "onboard", "--help"),
            )
            for command in commands:
                result = subprocess.run(command, cwd=root, check=False)
                if result.returncode:
                    return result.returncode
        return 0
    if mode == "--coverage-aggregate":
        from scripts.repository.ci.ci_job_aggregate import (
            CoverageAggregationError,
            combine_unit_coverage,
        )

        try:
            combine_unit_coverage(
                root,
                root / "coverage.xml",
                config_file=root / "pyproject.toml",
            )
        except (CoverageAggregationError, OSError) as error:
            print(error, file=sys.stderr)
            return 1
        return 0
    raise ValueError(f"unknown internal task: {mode}")
