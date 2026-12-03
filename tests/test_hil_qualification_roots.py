"""Explicit repository-root isolation for qualification validation."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

from scripts.hil import cli
from scripts.hil._qualification.context import resolve_root
from scripts.validate_hil_qualification import validate_matrix


def test_validation_uses_explicit_roots_for_interleaved_repositories(
    tmp_path: Path,
) -> None:
    first_root, second_root = tmp_path / "first", tmp_path / "second"
    evidence = "tests/hil/fixtures/shared.txt"
    payload = {
        "schema_version": 3,
        "generated_at": date.today().isoformat(),
        "revisions": [
            {
                "id": "same-revision",
                "model": "same-model",
                "hardware_version": "1",
                "raw_hardware_version": "1",
                "privacy_review": "pass",
                "runs": [{"run_id": "same-run", "evidence": [evidence]}],
            }
        ],
    }
    for root, content in (
        (first_root, "clean evidence\n"),
        (second_root, "MAC 00:11:22:33:44:55\n"),
    ):
        target = root / evidence
        target.parent.mkdir(parents=True)
        target.write_text(content, encoding="utf-8")
        (root / "matrix.json").write_text(json.dumps(payload), encoding="utf-8")

    def errors(root: Path) -> list[str]:
        return validate_matrix(
            payload,
            matrix_path=root / "matrix.json",
            require_pass=False,
            max_age_days=None,
            repo_root=root,
        )[0]

    first_errors = errors(first_root)
    second_errors = errors(second_root)
    assert any("Bluetooth MAC address" in error for error in second_errors)
    assert not any("Bluetooth MAC address" in error for error in first_errors)
    assert errors(first_root) == first_errors


def test_cli_root_does_not_follow_arbitrary_matrix_path(tmp_path: Path) -> None:
    assert (
        cli._matrix_repo_root(tmp_path / "external" / "matrix.json") == resolve_root()
    )
