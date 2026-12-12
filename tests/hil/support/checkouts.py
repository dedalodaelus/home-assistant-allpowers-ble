"""Shared temporary checkout builder for synthetic HIL qualification tests."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
import shutil
import subprocess

from scripts.hil.qualification import migrate_v1_to_v3


def _temporary_checkout(root: Path) -> tuple[Path, Path]:
    """Build an isolated Git checkout with an empty schema-v3 qualification matrix."""
    root.mkdir()
    repository_root = Path(__file__).resolve().parents[3]
    integration_source = repository_root / "custom_components" / "allpowers_ble"
    shutil.copytree(integration_source, root / "custom_components" / "allpowers_ble")
    for notice in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copyfile(repository_root / notice, root / notice)
    gitignore = root / ".gitignore"
    shutil.copyfile(repository_root / ".gitignore", gitignore)
    template = root / ".github/PULL_REQUEST_TEMPLATE.md"
    template.parent.mkdir(parents=True)
    shutil.copyfile(repository_root / ".github" / "PULL_REQUEST_TEMPLATE.md", template)
    matrix_path = root / "tests/hil/qualification_matrix.json"
    matrix_path.parent.mkdir(parents=True)
    matrix = migrate_v1_to_v3(
        {
            "schema_version": 1,
            "generated_at": datetime.now(UTC).date().isoformat(),
            "retention": "Sanitized public evidence only.",
            "verified_revisions": [
                {
                    "id": "r600-hw03",
                    "model": "ALLPOWERS R600",
                    "hardware_version": "0.3",
                    "raw_hardware_version": "0x03",
                    "privacy_review": "pass",
                    "routes": {},
                    "scenarios": {},
                    "write_capabilities": {},
                }
            ],
        }
    )
    matrix_path.write_text(json.dumps(matrix, indent=2) + "\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "test/bronze-e2e", str(root)], check=True)
    subprocess.run(
        ["git", "-C", str(root), "config", "user.name", "Synthetic test"], check=True
    )
    subprocess.run(
        ["git", "-C", str(root), "config", "user.email", "synthetic@example.invalid"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "config", "commit.gpgsign", "false"],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "add",
            ".github/PULL_REQUEST_TEMPLATE.md",
            ".gitignore",
            "tests/hil/qualification_matrix.json",
            "custom_components/allpowers_ble",
            "LICENSE",
            "THIRD_PARTY_NOTICES.md",
        ],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "commit", "-m", "test: initialize isolated matrix"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    return root, matrix_path
