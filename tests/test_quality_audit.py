"""Tests for the report-oriented release quality audit."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from scripts.quality_audit.analyzers import (
    _json_output,
    parse_pylint_output,
    parse_vulture_output,
    run_analyzers,
)
from scripts.quality_audit.cli import main
from scripts.quality_audit.report import write_reports
from scripts.quality_audit.source import source_files
from scripts.validate_workflow_contracts import _validate_quality_audit_contract


def _source_tree(root: Path) -> None:
    for relative in ("custom_components/allpowers_ble", "scripts", "tests"):
        (root / relative).mkdir(parents=True, exist_ok=True)
    (root / "custom_components/allpowers_ble" / "support.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )
    (root / "scripts" / "support.py").write_text("VALUE = 2\n", encoding="utf-8")
    (root / "tests" / "support.py").write_text("VALUE = 3\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[tool.ruff.lint.per-file-ignores]\n"tests/*" = '
        '["C901", "PLR0912", "PLR0915"]\n',
        encoding="utf-8",
    )
    (root / "pyproject.toml").write_text(
        '[tool.ruff.lint.per-file-ignores]\n"tests/*" = '
        '["C901", "PLR0912", "PLR0915"]\n',
        encoding="utf-8",
    )


def _analyzer_fixtures(root: Path) -> None:
    integration = root / "custom_components/allpowers_ble/findings.py"
    complexity = "\n".join(
        f"    if value == {index}:\n        return {index}" for index in range(12)
    )
    integration.write_text(
        "def complex_function(value):\n"
        + complexity
        + "\n    return -1\n\n"
        + "def unreachable_function():\n"
        + "    return 1\n"
        + "    unreachable_value = 2\n"
        + "    return unreachable_value\n\n"
        + "def unused_function():\n    return 99\n",
        encoding="utf-8",
    )
    duplicated_body = (
        "def duplicate(value):\n"
        "    first = value + 1\n"
        "    second = first + 2\n"
        "    third = second + 3\n"
        "    fourth = third + 4\n"
        "    return fourth\n"
    )
    (root / "scripts/duplicate_one.py").write_text(duplicated_body, encoding="utf-8")
    (root / "scripts/duplicate_two.py").write_text(duplicated_body, encoding="utf-8")
    branches = "\n".join(
        f"    if value == {index}:\n        value += 1" for index in range(16)
    )
    statements = "\n".join(f"    item_{index} = {index}" for index in range(82))
    (root / "scripts" / "structural.py").write_text(
        "def branch_heavy(value):\n" + branches + "\n    return value\n\n"
        "def statement_heavy():\n" + statements + "\n    return item_81\n",
        encoding="utf-8",
    )


def test_real_analyzers_report_complexity_dead_code_duplication_and_unreachable(
    tmp_path: Path,
) -> None:
    _source_tree(tmp_path)
    _analyzer_fixtures(tmp_path)

    report = run_analyzers(tmp_path)

    cc_blocks = [
        block
        for blocks in report["radon"]["integration_scripts"].values()
        for block in blocks
    ]
    assert any(
        block["name"] == "complex_function" and block["rank"] == "C"
        for block in cc_blocks
    )
    assert any(
        "unused_function" in item["message"] for item in report["vulture"]["findings"]
    )
    pylint_ids = {item["message-id"] for item in report["pylint"]["findings"]}
    assert {"R0801", "W0101", "R0912", "R0915"} <= pylint_ids
    output = tmp_path / "audit-output"
    write_reports(
        output,
        tmp_path,
        "a" * 40,
        "b" * 40,
        "c" * 64,
        False,
        "manual",
        report,
        "a" * 40,
        "b" * 40,
        "c" * 64,
        True,
        report,
        1.25,
    )
    metadata = json.loads((output / "audit.json").read_text(encoding="utf-8"))
    summary = (output / "summary.md").read_text(encoding="utf-8")
    assert metadata["status"] == "completed"
    assert metadata["candidate_tree"] == "b" * 40
    assert metadata["evidence_kind"] == "manual"
    assert metadata["analyzer_commands"]["candidate"]["vulture"][0] == "vulture"
    assert metadata["analyzer_exit_codes"]["candidate"]["vulture"] == 3
    assert metadata["analyzer_exit_codes"]["candidate"]["pylint"] == 12
    assert "tests/*` ignores `C901`, `PLR0912`, `PLR0915`" in summary
    assert "tests/test_ruff_policy.py" not in summary
    assert (output / "candidate-pylint.json").is_file()
    assert (output / "baseline-radon-maintainability.json").is_file()


def test_vulture_findings_exit_status_is_completed_report_data() -> None:
    output = "sample.py:4: unused function 'candidate' (80% confidence, 2 lines)"
    assert parse_vulture_output(output, 3) == [
        {
            "path": "sample.py",
            "line": 4,
            "message": "unused function 'candidate'",
            "confidence": 80,
        }
    ]
    assert parse_vulture_output("", 0) == []


@pytest.mark.parametrize("exit_code", [1, 2])
def test_vulture_invalid_input_or_arguments_fail_closed(exit_code: int) -> None:
    with pytest.raises(RuntimeError, match="execution failed"):
        parse_vulture_output("", exit_code)


def test_pylint_findings_exit_status_is_reported_but_execution_errors_fail() -> None:
    finding = {
        "message-id": "R0912",
        "type": "refactor",
        "path": "scripts/sample.py",
        "line": 1,
        "message": "Too many branches",
    }
    assert parse_pylint_output(json.dumps([finding]), 8) == [finding]
    with pytest.raises(RuntimeError, match="execution failed"):
        parse_pylint_output("[]", 2)
    with pytest.raises(RuntimeError, match="invalid or missing JSON"):
        parse_pylint_output("", 0)
    with pytest.raises(RuntimeError, match="unexpected diagnostic"):
        parse_pylint_output(json.dumps([{"message-id": "E0001"}]), 2)


def test_missing_radon_output_is_not_a_clean_report() -> None:
    with pytest.raises(RuntimeError, match="invalid or missing JSON"):
        _json_output("Radon", "")


def test_source_inventory_excludes_generated_and_environment_directories(
    tmp_path: Path,
) -> None:
    _source_tree(tmp_path)
    generated = tmp_path / "scripts/.pytest-tmp-run/generated.py"
    environment = tmp_path / "tests/.venv/installed.py"
    generated.parent.mkdir()
    environment.parent.mkdir()
    generated.write_text("pass\n", encoding="utf-8")
    environment.write_text("pass\n", encoding="utf-8")
    files = source_files(tmp_path)
    assert Path("scripts/support.py") in files
    assert all(".pytest-tmp-run" not in path.as_posix() for path in files)
    assert all(".venv" not in path.parts for path in files)


def test_invalid_manual_ref_returns_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = main(
        [
            "resolve-ref",
            "--ref=--upload-pack=malicious",
            "--repository-root",
            str(tmp_path),
        ]
    )
    assert result == 1
    assert "non-empty branch, tag, or commit SHA" in capsys.readouterr().err


def test_manual_ref_resolves_same_repository_branch_tag_and_commit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = tmp_path / "remote.git"
    source = tmp_path / "source"
    trusted = tmp_path / "trusted"
    subprocess.run(
        ["git", "init", "--bare", str(remote)], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "init", "--initial-branch=main", str(source)],
        check=True,
        capture_output=True,
    )
    for key, value in (
        ("user.name", "Quality audit test"),
        ("user.email", "audit@example.invalid"),
    ):
        subprocess.run(
            ["git", "-C", str(source), "config", key, value],
            check=True,
            capture_output=True,
        )
    (source / "tracked.txt").write_text("revision\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(source), "add", "tracked.txt"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(source),
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            "seed",
        ],
        check=True,
        capture_output=True,
    )
    commit = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(source), "tag", "v1"], check=True)
    subprocess.run(
        ["git", "-C", str(source), "remote", "add", "origin", str(remote)],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(source), "push", "origin", "main", "--tags"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main"],
        check=True,
    )
    subprocess.run(
        ["git", "clone", str(remote), str(trusted)],
        check=True,
        capture_output=True,
    )

    for reference in ("branch:main", "tag:v1", commit):
        assert (
            main(["resolve-ref", "--ref", reference, "--repository-root", str(trusted)])
            == 0
        )
        assert capsys.readouterr().out.strip() == commit


def test_workflow_contract_keeps_audit_triggers_and_permissions() -> None:
    errors: list[str] = []
    _validate_quality_audit_contract(errors)
    assert errors == []
