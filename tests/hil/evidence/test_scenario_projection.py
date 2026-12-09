"""Private scenario checkpoint validation before public evidence projection."""

from __future__ import annotations

from scripts.hil._qualification import context as qualification_context

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from scripts.hil.api import HAAPIError
from scripts.hil.evidence import build_public, export_archive, verify_public_archive
from tests.hil.support.archives import _captured_archive, _matrix


def test_standalone_verifier_import_does_not_load_projections() -> None:
    code = """
import sys
from scripts.hil._evidence.archive_reader import verify_public_archive

assert callable(verify_public_archive)
assert "scripts.hil.evidence" not in sys.modules
assert not any(
    name.startswith("scripts.hil._evidence.projection") for name in sys.modules
)
"""
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.parametrize(
    ("field", "replacement", "error"),
    [
        ("run_id", "fedcba9876543210", "identity does not match"),
        ("schema_version", 3, "Unsupported private HIL scenario schema"),
        ("schema_version", True, "Unsupported private HIL scenario schema"),
        ("schema_version", 2.0, "Unsupported private HIL scenario schema"),
        ("qualification_status", "qualified", "identity does not match"),
        ("scenario_id", "unknown_scenario", "identity does not match"),
        ("steps", {}, "identity does not match"),
        ("steps", "too_many", "identity does not match"),
    ],
)
def test_export_rejects_invalid_private_scenario_checkpoint(
    tmp_path: Path, field: str, replacement: Any, error: str
) -> None:
    archive = _captured_archive(tmp_path, "local_adapter", "1.1", "0123456789abcdef")
    checkpoint_path = archive.parent / "private" / "scenarios.json"
    checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    if replacement == "too_many":
        checkpoint[field] = checkpoint[field] * 129
    else:
        checkpoint[field] = replacement
    checkpoint_path.write_text(json.dumps(checkpoint), encoding="utf-8")
    original_archive = archive.read_bytes()

    with pytest.raises(HAAPIError, match=error):
        build_public(archive.parent)
    with pytest.raises(HAAPIError, match=error):
        export_archive(archive.parent, confirmed=True)
    assert archive.read_bytes() == original_archive
    archive.unlink()
    with pytest.raises(HAAPIError, match=error):
        export_archive(archive.parent, confirmed=True)
    assert not archive.exists()


def test_export_accepts_unchanged_private_scenario_checkpoint(tmp_path: Path) -> None:
    archive = _captured_archive(tmp_path, "local_adapter", "1.1", "0123456789abcdef")

    _, files, _ = build_public(archive.parent)
    assert json.loads(files["scenarios.json"])["qualification_status"] == "inconclusive"
    assert export_archive(archive.parent, confirmed=True) == archive
    verify_public_archive(archive)


def test_cli_report_export_and_import_dry_run_share_captured_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil.cli import main

    archive = _captured_archive(
        tmp_path / "source", "local_adapter", "1.1", "0123456789abcdef"
    )
    run_directory = archive.parent
    report_path = run_directory / "public" / "report.md"
    assert report_path.is_file()
    assert archive.is_file()
    report_path.unlink()
    archive.unlink()
    assert not report_path.exists()
    assert not archive.exists()
    assert main(["report", str(run_directory)]) == 0
    assert report_path.is_file()
    assert "Qualification: **inconclusive**" in report_path.read_text(encoding="utf-8")
    assert main(["export", str(run_directory), "--confirm-export"]) == 0
    assert archive.is_file()
    assert '"qualification_status": "inconclusive"' in capsys.readouterr().out

    matrix_path = _matrix(tmp_path)
    matrix_before = matrix_path.read_bytes()
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    import scripts.hil.cli as cli

    monkeypatch.setattr(
        cli,
        "import_archive",
        lambda archive_path, *, matrix_path, apply=False, repo_root=None: (
            _import_archive(
                archive_path, matrix_path=matrix_path, apply=apply, repo_root=tmp_path
            )
        ),
    )
    assert (
        main(["import", str(archive), "--matrix", str(matrix_path), "--dry-run"]) == 0
    )
    assert matrix_path.read_bytes() == matrix_before
    assert not (tmp_path / "tests" / "hil" / "fixtures").exists()


def _import_archive(
    archive_path: Path, *, matrix_path: Path, apply: bool, repo_root: Path
) -> int:
    from scripts.hil.importer import import_archive

    return import_archive(
        archive_path, matrix_path=matrix_path, apply=apply, repo_root=repo_root
    )
